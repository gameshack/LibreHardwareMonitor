# Checking the sensor names of Gigabyte boards

**This script is now maintained in [mainboard-hw-tools](https://github.com/gameshack/mainboard-hw-tools/tree/main/check-names), together with the one for the other makers.** This branch stays as it is, because pull requests link to it.

Since [#2718](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/pull/2718), LibreHardwareMonitor (LHM) has the sensor names of 884 more Gigabyte boards. They come from a table in each board's own BIOS. With the files here you can check any of them yourself.

## Check a BIOS file
Download a BIOS from the board's support page on gigabyte.com, then:

```
python check.py mb_bios_z790-aorus-xtreme_8arpt002_f15.zip
```

The zip as downloaded is enough. The script finds the board's name in the BIOS, and any BIOS version works. It prints the BIOS's table next to LHM's names:

```
  first chip                 BIOS                               LibreHardwareMonitor
    voltage       1   +3.3V                      x 1.649 +3.3V                    x 1.649 same
    temperature   1   PCH                                PCH                              same
    fan           4   CPU_OPT Fan                        CPU Optional Fan                 same
  second chip                 BIOS                               LibreHardwareMonitor
    fan           0   SYS_FAN5_PUMP                      System Fan #5 / Pump             same
  ...
  Result: no differences
```

You need Python 3.9 or newer. For the voltage factors also run `pip install capstone` (a disassembler); without it only the names are compared. The script reads the file in memory. It doesn't run or install anything from it.

## Other ways
| Command | What it does |
|---|---|
| `python check.py "Z790 AORUS XTREME"` | downloads that board's BIOS from Gigabyte's server first |
| `python check.py --random 3` | the same for three boards by chance |
| `python check.py FILE --lhm DIR` | compares with a local checkout of LHM |
| `python check.py FILE --branch gb-board-fixes` | compares with a branch of this fork instead of LHM's master |

## Look it up without running anything
- [inputs/](inputs) has the result for every input of every board, one table per commit of the pull request.
- [boards.csv](boards.csv) lists the 1,012 BIOS files with their download links and SHA-256. Gigabyte deletes old versions after a while, so some links will stop working.

## Result for all boards
| Result | Inputs | Meaning |
|---|---|---|
| same | 16,850 | LHM's name and factor are those of the BIOS table |
| supply inside the chip | 2,290 | 3.3 V standby and battery. They are the same on every board, and the table leaves them out |
| on purpose | 149 | the table and the BIOS's own Setup pages disagree, see below |
| third chip | 59 | fans on an IT57xx, which LHM doesn't read |
| only numbered | 11 | revisions with the same board name but different sensors: LHM can't tell them apart |
| not in the BIOS table | 11 | the same case, seen from the revision that doesn't have the sensor |
| not an input that LHM reads | 1 | C621 AORUS XTREME, input 18 |
| **different, missing** | **0** | |

"On purpose" are these:

| BIOS table | LHM | Why |
|---|---|---|
| DRAM Voltage | CPU System Agent | LGA1851: Setup shows CPU VCCSA on all 77 boards, and no DRAM voltage. Gigabyte Control Center does too |
| DRAM Voltage | VCCFAFIVRA | W790 AI TOP: Setup and Gigabyte Control Center |
| SYS_FAN3, SYS_FAN2 | PCH Fan | X570 and TRX40: Setup calls this header PCH_FAN. It is the chipset fan |
| CPU VRIN | CPU System Agent | 100 series: these CPUs have no VRIN, and four owners' boards read 1.07 to 1.31 V |
| CPU Vcore | CPU VRIN | X299: Gigabyte Control Center has VRIN for all CPUs but two, and an owner's i9-7980XE reads 1.79 V |

**Does the table tell the truth?** LHM already had names for some Gigabyte boards, written by hand over the years. On those boards 2,175 of 2,228 names and 903 of 915 voltage factors are the ones in the BIOS table (125 BIOS files, LHM of 2026-12-24). Of the rest, most are mistakes in LHM that [gb-board-fixes](https://github.com/gameshack/LibreHardwareMonitor/tree/gb-board-fixes) corrects.

**What this can't show:** that a header or a voltage is really wired as the BIOS says. Only a reading on the board does.
