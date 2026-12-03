# potalog

A lean, keyboard-only terminal logger for **Parks on the Air** activators.
Built for low-power field laptops: one Python file, standard library only
(curses), about 15 MB of RAM and no CPU use while idle.

## Install

```
chmod +x potalog.py
./potalog.py                      # prompts for call and park
./potalog.py -c K5XYZ -p US-4567  # or give them up front
./potalog.py -c K5XYZ -p US-4567,US-4568 -s NM   # 2-fer on a state line
./potalog.py -c K5GAR -p US-4567 -o K5XYZ        # club call, you operating
```

Python 3.8+ is all it needs (Linux Mint ships it).

## Logging

Type on one line, in any order, and press Enter:

| You type | Result |
|---|---|
| `k8ers` | logs K8ERS on the current band and mode with default RST |
| `k8ers 57` | one report = RST received |
| `k8ers 55 57` | two reports = sent, received |
| `n0aw us-0008` | park-to-park (add more refs for their 2-fer) |
| `w5rb #nice sig` | comment after `#` |
| `40m`, `ssb`, `7.255` | alone, these change band, mode, or frequency |
| `w5rb 7.255 lsb` | changes apply, then the QSO is logged |
| `w5rb @1342` | explicit UTC time, for transcribing a paper log |

Commands: `/undo`, `/del N` or `/del CALL`, `/x` (export), `/park US-1,US-2`, `/op CALL`,
`/state NM`, `/date YYYYMMDD` (backfill; use `@HHMM` on entries), `/date off`,
`/help`, `/q`.

Dupes (same call, band, mode, and park-to-park ref on the same UTC day) are
flagged. Press Enter again to log one anyway.

`/del K8ERS` removes K8ERS if it was logged once at the current park. If the
call appears more than once (another band, a deliberate dupe, or a P2P 2-fer),
it lists the matches with their numbers so you can `/del N` the right one.

## Files

* `~/potalog/<CALL>.jsonl` holds the journal. Each QSO is fsync'd to disk the
  moment you press Enter. Ctrl-C, a dead battery, or a closed lid won't lose it.
* `~/potalog/export/CALL@PARK-YYYYMMDD.adi` holds the upload-ready ADIF. There is
  one file per park per UTC day, so multi-park activations need no hand-editing.
  Export runs on `/x` and automatically on quit.

Set `POTALOG_HOME` to keep data somewhere else, such as an SD card.

## Fields written
STATION_CALLSIGN, OPERATOR (if set), CALL, QSO_DATE, TIME_ON, BAND, FREQ
(if given), MODE/SUBMODE, RST_SENT, RST_RCVD, MY_SIG=POTA, MY_SIG_INFO, MY_STATE
(if set), SIG/SIG_INFO (park-to-park), and COMMENT. These follow the POTA
ADIF technical reference.

## Clock check
POTA tallies by UTC and rejects future-dated QSOs. The header shows a live UTC
clock. Verify it against a GPS or WWV before you start, especially on
dual-boot machines using `timedatectl set-local-rtc 1`.
