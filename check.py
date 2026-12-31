#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Compares LibreHardwareMonitor's sensor names for a board with the names in the board's own BIOS.

  python check.py FILE                        a BIOS from the maker's website, any version: the zip as downloaded, or the file in it.
                                              The board's name is in the BIOS, nothing else is needed
  python check.py "MAG B860 TOMAHAWK WIFI"    downloads that board's BIOS from the maker's server
  python check.py --random 3                  the same for three boards by chance (--maker MSI: only of this maker)
  --board NAME                                the board's name, if the BIOS doesn't have it (many ASRock boards)
  --branch NAME                               a branch of github.com/gameshack/LibreHardwareMonitor instead of LibreHardwareMonitor's master
  --lhm DIR                                   a local checkout of LibreHardwareMonitor instead

Needs Python 3.9 or newer, and for ASRock and NZXT the package capstone. Nothing from the BIOS is executed or installed. The file is read in memory.

bios.py unpacks the image, one file per maker (msi.py) finds the names and inputs in it, lhm.py reads LibreHardwareMonitor's source code.
"""
import argparse
import collections
import concurrent.futures
import csv
import hashlib
import lzma
import os
import random
import re
import struct
import sys
import urllib.request
import zipfile

import asrock
import asus
import bios
import lhm
import msi

MAKERS = {"ASUS": asus, "MSI": msi, "ASRock": asrock, "NZXT": asrock}
HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = "https://raw.githubusercontent.com/{}/LibreHardwareMonitor/{}/"
FOLDER = "LibreHardwareMonitorLib/Hardware/Motherboard/"
Line = collections.namedtuple("Line", "kind input bios factor lhm lhm_factor result")


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "sensor-name-check/1.0"}), timeout=120) as r:
        return r.read()


def source(folder, branch, name):
    if folder:
        with open(os.path.join(folder, FOLDER, name), encoding="utf-8-sig") as f:
            return f.read()
    return get((SOURCE.format("gameshack", branch) if branch else SOURCE.format("LibreHardwareMonitor", "master")) + FOLDER + name).decode("utf-8-sig")


def read(blob):
    """(maker's module, board names, {chip: sensors}) of a BIOS file."""
    mods = bios.modules(blob)
    for maker in MAKERS.values():
        chips = {chip: sensors for chip, sensors in maker.read(mods).items() if sensors}
        if chips:
            return maker, maker.board_names(mods), chips
    return None, sorted({n for maker in MAKERS.values() for n in maker.board_names(mods)}), {}


def names_by_file(path, rows):
    """Boards in boards.csv whose BIOS files are named like this one, whatever the version: Z690 Extreme(9.04)ROM.zip."""
    def start(name):
        return re.split(r"\(", os.path.basename(name).lower())[0] if "(" in name else os.path.basename(name).lower()
    return sorted({r["Board"] for r in rows if start(r["File"]) == start(path)})


def compare(maker, chip, sensors, shown):
    """[Line]. shown is what lhm.Settings gives for this board."""
    built_in, supplies = maker.BUILT_IN.get(chip, {}), maker.SUPPLIES.get(chip, {})
    names = {kind: [s.name for s in sensors if s.kind == kind] for kind in bios.KINDS}
    names["control"] = names["fan"]                                             # Pump Fan #1 stays #1 if #2 can't be controlled
    also = {x: word for word, numbers in getattr(maker, "ALSO", {}).items() for x in numbers if any(s.input == word for s in sensors) and word not in [k[1] for k in shown]}
    shown = {(kind, also.get(place, place) if kind == "temperature" else place): found for (kind, place), found in shown.items()}
    here = collections.defaultdict(list)
    for s in sensors:
        here[s.kind, s.input].append(s)
    lines = []
    for s in sensors:
        want = maker.in_lhm(s.kind, s.name, names[s.kind], chip)
        found = shown.get((s.kind, s.input))
        factor = None
        if s.input is None:
            result = s.note
        elif not found or found.hidden:
            result = "MISSING"
        else:
            if s.kind == "voltage":
                factor = found.factor * built_in.get(s.input, 1)
            words = found.name.lower()
            others = {maker.in_lhm(o.kind, o.name, names[o.kind], chip).lower() for o in here[s.kind, s.input]}
            if re.fullmatch(r"(voltage|temperature|fan|sensor) #\d+", words):
                result = "only numbered"
            elif words == want.lower():
                result = "same"
            elif len(others) > 1 and (words in others or set(words.split(" / ")) <= others):
                result = "two names for one input"
            elif getattr(maker, "plain", str)(words) == getattr(maker, "plain", str)(want.lower()):
                result = "same, other words"
            else:
                result = "DIFFERENT"
            if factor and s.factor and result.startswith(("same", "two")) and abs(factor / s.factor - 1) > 0.02:
                result = "DIFFERENT FACTOR"
        if s.note and result.startswith("same"):
            result += f", but {s.note}"
        if result.isupper() and (why := getattr(maker, "on_purpose", lambda *a: "")(s, found, chip)):
            result = f"on purpose: {why}"
        lines.append(Line(s.kind, s.input, s.name, s.factor, found.name if found and not found.hidden else "", factor, result))
    for (kind, place), found in shown.items():
        if (kind, place) in here or found.hidden or re.fullmatch(r"(Voltage|Temperature|Fan) #\d+", found.name):
            continue
        why = getattr(maker, "explained", lambda *a: "")(kind, place, found, chip)
        lines.append(Line(kind, place, "", None, found.name, found.factor * built_in.get(place, 1) if kind == "voltage" else None,
                          "supply inside the chip" if kind == "voltage" and place in supplies else f"not in the BIOS: {why}" if why else "not in the BIOS"))
    return sorted(lines, key=lambda x: (bios.KINDS.index(x.kind), x.input is None, str(x.input).rjust(3)))


def number(x):
    return "" if x is None else f"{x:.3f}".rstrip("0").rstrip(".")


def show(lines):
    print(f"\n    {'':18}{'BIOS':30}{'LibreHardwareMonitor':30}")
    for x in lines:
        left = f"{x.bios:18.18} {'x ' + number(x.factor) if x.factor and x.input is not None else '':9}"
        right = f"{x.lhm:21} {'x ' + number(x.lhm_factor) if x.lhm_factor else '':8}"
        print(f"    {x.kind:12}{'' if x.input is None else x.input:>4}  {left}  {right}{x.result}")
    counts = collections.Counter(x.result.split(":")[0] for x in lines)
    print("\n  " + "; ".join(f"{v} {k}" for k, v in counts.most_common()))
    return counts


def check(blob, path, board, rows, models, settings):
    """Prints the comparison for one BIOS. False if something is different or can't be read."""
    try:
        maker, names, chips = read(blob)
    except (struct.error, lzma.LZMAError, zipfile.BadZipFile, ValueError) as e:
        print(f"  the file can't be read: {e}")
        return False
    print(f"  board names in the BIOS: {', '.join(names) or 'none found'}")
    if board or not names and (board := names_by_file(path, rows)):
        names = board
        print(f"  taken as: {', '.join(names)}")
    if not chips:
        print("  no sensor table found. README.md says which boards have one.")
        return False
    if not names:
        print("  this BIOS doesn't have the board's name. Please give it: --board NAME")
        return False
    good, groups = True, []                                         # names that get the same settings are shown once
    for name in names:
        model = lhm.model_of([name], models)
        shown = {chip: settings_for(settings, maker, chip, name, model) for chip in chips}
        same = next((g for g in groups if g[1] == shown and bool(g[2]) == bool(model)), None)
        if same:
            same[0].append(name)
        else:
            groups.append(([name], shown, model))
    for group, shown, model in groups:
        if not model:
            print(f"\n  {', '.join(group)}: not in LibreHardwareMonitor. This is what it shows for boards it doesn't know:")
            for chip, sensors in chips.items():
                print(f"  {chip}")
                show(compare(maker, chip, sensors, shown[chip]))
            continue
        ours = any(r["Board"].lower() in {n.lower() for n in group} for r in rows)
        print(f"\n  {', '.join(group)}" + ("" if ours else " (LibreHardwareMonitor's settings for this board were not made from the BIOS)"))
        wrong = 0
        for chip, sensors in chips.items():
            print(f"  {chip}")
            wrong += sum(v for k, v in show(compare(maker, chip, sensors, shown[chip])).items() if k.isupper())
        print("  Result: " + (f"{wrong} differences" if wrong else "no differences"))
        good &= not wrong
    return good


def settings_for(settings, maker, chip, board, model):
    of = getattr(maker, "maker_of", lambda name: maker.MAKER)(board)
    chip = getattr(maker, "chip_of", lambda chip, board: chip)(chip, board)
    return settings(maker.LABELS.get(chip, chip), of.replace(" ", ""), model or "-")


def one_file(job):
    group, path = job
    with open(path, "rb") as f:
        blob = f.read()
    maker, names, chips = read(blob)
    return group, os.path.basename(path), hashlib.sha256(blob).hexdigest(), chips


def everything(rows, folder, models, settings, out, workers):
    """--folder: all boards from downloaded files; writes the tables that are in inputs/."""
    files = {}
    for r in rows:
        files.setdefault((r["Maker"], r["File"]), []).append(r)
    jobs = [((m, f), os.path.join(folder, m.lower(), f)) for m, f in files]
    counts, bad, tables = collections.Counter(), [], collections.defaultdict(list)
    with concurrent.futures.ProcessPoolExecutor(workers) as pool:
        for key, name, sha, chips in pool.map(one_file, jobs, chunksize=2):
            maker = MAKERS[key[0]]
            for row in files[key]:
                board, model = row["Board"], lhm.model_of([row["Board"]], models)
                if row["SHA-256"] and row["SHA-256"] != sha:
                    bad.append((board, name, "other file"))
                if not chips or not model:
                    bad.append((board, name, "no table" if not chips else "not in LibreHardwareMonitor"))
                    continue
                for chip, sensors in chips.items():
                    for x in compare(maker, chip, sensors, settings_for(settings, maker, chip, board, model)):
                        counts[key[0], x.result.split(":")[0]] += 1
                        if x.result.isupper() or x.result == "only numbered":
                            bad.append((board, chip, name, *x))
                        tables[key[0], row["Group"]].append((board, row["BIOS"], chip, *x))
    for (maker, group), lines in tables.items():
        os.makedirs(os.path.join(out, maker.lower()), exist_ok=True)
        with open(os.path.join(out, maker.lower(), group + ".csv"), "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(("Board", "BIOS", "Chip", "Kind", "Input", "Name in the BIOS", "Factor", "Name in LHM", "Factor in LHM", "Result"))
            w.writerows((*x[:4], "" if x[4] is None else x[4], x[5], number(x[6]), x[7], number(x[8]), x[9]) for x in lines)
    return counts, bad


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", nargs="*", metavar="FILE or BOARD")
    p.add_argument("--random", type=int, metavar="N")
    p.add_argument("--maker", choices=sorted(MAKERS))
    p.add_argument("--board", metavar="NAME", action="append")
    p.add_argument("--branch", metavar="NAME")
    p.add_argument("--lhm", metavar="DIR")
    p.add_argument("--folder", help=argparse.SUPPRESS)
    p.add_argument("--out", default=os.path.join(HERE, "inputs"), help=argparse.SUPPRESS)
    p.add_argument("--jobs", type=int, default=os.cpu_count(), help=argparse.SUPPRESS)
    a = p.parse_args()
    with open(os.path.join(HERE, "boards.csv"), encoding="utf-8", newline="") as f:
        boards = [r for r in csv.DictReader(f) if not a.maker or r["Maker"] == a.maker]
    if not (a.what or a.random or a.folder):
        p.print_help()
        return 2
    files = [w for w in a.what if os.path.isfile(w)]
    rows = random.sample(boards, a.random) if a.random else []
    for wanted in (w for w in a.what if w not in files):
        found = [r for r in boards if wanted.lower() in (r["Board"].lower(), re.sub(r" ?\(MS-\w+\)$", "", r["Board"]).lower())]
        if not found:
            close = sorted({r["Board"] for r in boards if wanted.lower() in r["Board"].lower()})
            sys.exit(f"{wanted} is neither a file nor a name in boards.csv." + (f" Similar names: {', '.join(close[:20])}" if close else ""))
        rows += found
    models, settings = lhm.models(source(a.lhm, a.branch, "Identification.cs")), lhm.Settings(source(a.lhm, a.branch, "SuperIOHardware.cs"))
    if a.folder:
        counts, bad = everything(boards, a.folder, models, settings, a.out, a.jobs)
        print(*(f"{v:6} {k[0]}: {k[1]}" for k, v in sorted(counts.items(), key=lambda x: (x[0][0], -x[1]))), f"{len(bad)} to look at", *bad[:60], sep="\n")
        return 0
    good = True
    for path in files:
        print(f"\n{path}")
        with open(path, "rb") as f:
            good &= check(f.read(), path, a.board, boards, models, settings)
    for row in rows:
        print(f"\n{row['Board']}, BIOS {row['BIOS']}: {row['Link']}")
        try:
            blob = get(row["Link"])
        except OSError as e:
            print(f"  not downloaded: {e}. Any other version from the board's support page works too: python check.py FILE")
            good = False
            continue
        print("  SHA-256 as in boards.csv" if hashlib.sha256(blob).hexdigest() == row["SHA-256"] else "  not the file that boards.csv was made from (other SHA-256)")
        good &= check(blob, row["File"], [row["Board"]], boards, models, settings)
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
