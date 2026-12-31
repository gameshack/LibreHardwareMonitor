# Checking the sensor names of MSI, ASUS, ASRock and NZXT boards

**This script is now maintained in [mainboard-hw-tools](https://github.com/gameshack/mainboard-hw-tools/tree/main/check-names), together with the one for the other makers.** This branch stays as it is, because pull requests link to it.

The pull requests that name the sensors of these boards in LibreHardwareMonitor (LHM) take the names from each board's own BIOS. With the files here you can check any of these boards yourself. For Gigabyte boards there is [another script](https://github.com/gameshack/LibreHardwareMonitor/tree/gb-board-names-check).

| Maker | Boards | Branch with the names |
|---|---|---|
| MSI | 640 | [msi-board-names](https://github.com/gameshack/LibreHardwareMonitor/tree/msi-board-names) |
| ASUS | 830 | [asus-board-names](https://github.com/gameshack/LibreHardwareMonitor/tree/asus-board-names) |
| ASRock | 196 | [asrock-board-names](https://github.com/gameshack/LibreHardwareMonitor/tree/asrock-board-names) |
| NZXT | 10 | [nzxt-board-names](https://github.com/gameshack/LibreHardwareMonitor/tree/nzxt-board-names) |

A few MSI boards go by two names, so the number is a little higher than in the pull request.

## Check a BIOS file
Download a BIOS from the board's support page, then:

```
python check.py 7E40v1AB.zip --branch msi-board-names
```

The zip as downloaded is enough. The script finds the board's name in the BIOS, and any BIOS version works. It prints the BIOS's names next to LHM's:

```
                  BIOS                          LibreHardwareMonitor
voltage        0  System 12V         x 12       +12V                  x 12    same
voltage        1  System 5V          x 5        +5V                   x 5     same
temperature    0  CPU Core                      CPU Core                      same
temperature    1  System                        System                        same
fan            0  CPU Fan 1                     CPU Fan                       same
fan            1  PUMP_SYS Fan 1                Pump Fan                      same
control        0  CPU Fan 1                     CPU Fan                       same
control        1  PUMP_SYS Fan 1                Pump Fan                      same
...
Result: no differences
```

You need Python 3.9 or newer. For ASRock and NZXT also run `pip install capstone` (a disassembler), because their BIOS has no table, only code. The script reads the file in memory. It doesn't run or install anything from it.

## Other ways
| Command | What it does |
|---|---|
| `python check.py "MAG B860 TOMAHAWK WIFI" --branch msi-board-names` | downloads that board's BIOS from the maker's server first |
| `python check.py --random 3 --maker ASUS --branch asus-board-names` | the same for three ASUS boards by chance |
| `python check.py FILE` | compares with LHM as it is today. For a board that LHM doesn't know, it shows what LHM displays now |
| `python check.py FILE --board "B660M Pro RS"` | gives the board's name. Many ASRock BIOS files don't have it |
| `python check.py FILE --lhm DIR` | compares with a local checkout of LHM |

## Look it up without running anything
- [inputs/](inputs) has the result for every input of every board, one table per commit of the pull requests.
- [boards.csv](boards.csv) lists the 1,487 BIOS files with their download links and SHA-256. The makers replace old versions after a while, so some links will stop working.

## Result for all boards
| Result | MSI | ASUS | ASRock | NZXT | Meaning |
|---|---|---|---|---|---|
| same | 12,510 | 12,777 | 2,857 | 164 | LHM's name and factor are those of the BIOS |
| supply inside the chip | 3,091 | 2,480 | 519 | 24 | 3.3 V standby, battery and others. They are the same on every board, and the BIOS doesn't show them. On ASUS boards also Vcore, if the table doesn't have it |
| two names for one input | 47 | 0 | 0 | 0 | the BIOS shows the same input twice, LHM has one of the names or both |
| not on this chip | 982 | 2,368 | 0 | 0 | the BIOS reads it from the embedded controller, a DIMM, the CPU, the chipset or a further chip |
| LHM can't read it | 0 | 97 | 145 | 19 | the register isn't in LHM's list for the chip, or the BIOS passes on another sensor without saying which |
| not in the BIOS | 24 | 571 | 1,021 | 73 | mostly fan outputs: ASRock's page and ASUS's ITE boards don't say which output belongs to a fan. The output with the fan's number is listed |
| on purpose | 7 | 0 | 12 | 0 | the reason is in the table of the board |
| **different, missing** | **0** | **0** | **0** | **0** | |

**Not covered here:** 101 older ASUS boards (100 to 300 series, X299, X399). Their BIOS has no table, and the code behind the monitor page needs a larger emulator than this script has.

**What this can't show:** that a header or a voltage is really wired as the BIOS says. Only a reading on the board does.

## How it works
| File | Content |
|---|---|
| [bios.py](bios.py) | takes the BIOS image apart ([lzhuf.py](lzhuf.py) unpacks the older compression) |
| [msi.py](msi.py), [asus.py](asus.py), [asrock.py](asrock.py) | one reader per maker. The top of each file says where that maker's BIOS keeps names, inputs and factors |
| [x86.py](x86.py) | follows ASRock's code step by step, against a pretended chip |
| [lhm.py](lhm.py) | reads LHM's source code: walks through the switches in SuperIOHardware.cs the way the program does |
| [check.py](check.py) | compares both |
