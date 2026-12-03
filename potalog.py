#!/usr/bin/env python3
"""
potalog - a lean terminal logger for Parks on the Air (POTA) activators.

Python 3.8+ standard library only (curses). No pip installs.
Every QSO is appended to a journal and fsync'd to disk immediately,
so a dead battery or a closed lid never costs you a contact.

Exports POTA-ready ADIF files named  CALL@PARK-YYYYMMDD.adi
(one per park, per UTC day, so 2-fers/3-fers are handled automatically).
"""
import argparse
import configparser
import curses
import json
import os
import re
import sys
from datetime import datetime, timezone, timedelta

VERSION = "0.1.0"
HOME = os.path.expanduser(os.environ.get("POTALOG_HOME", "~/potalog"))
CONF = os.path.join(HOME, "potalog.ini")
EXPORT_DIR = os.path.join(HOME, "export")

# ---------------------------------------------------------------- reference data
BANDS = [  # ADIF band name, low MHz, high MHz
    ("2190M", 0.1357, 0.1378), ("630M", 0.472, 0.479), ("160M", 1.8, 2.0),
    ("80M", 3.5, 4.0), ("60M", 5.06, 5.45), ("40M", 7.0, 7.3),
    ("30M", 10.1, 10.15), ("20M", 14.0, 14.35), ("17M", 18.068, 18.168),
    ("15M", 21.0, 21.45), ("12M", 24.89, 24.99), ("10M", 28.0, 29.7),
    ("6M", 50.0, 54.0), ("2M", 144.0, 148.0), ("1.25M", 222.0, 225.0),
    ("70CM", 420.0, 450.0),
]
BAND_NAMES = {b[0] for b in BANDS}

# what you type -> (ADIF MODE, ADIF SUBMODE, default RST)
MODES = {
    "CW": ("CW", "", "599"), "SSB": ("SSB", "", "59"),
    "USB": ("SSB", "USB", "59"), "LSB": ("SSB", "LSB", "59"),
    "AM": ("AM", "", "59"), "FM": ("FM", "", "59"),
    "FT8": ("FT8", "", ""), "FT4": ("MFSK", "FT4", ""),
    "JS8": ("MFSK", "JS8", ""), "RTTY": ("RTTY", "", "599"),
    "PSK31": ("PSK", "PSK31", "599"), "SSTV": ("SSTV", "", ""),
}

CALL_RE = re.compile(r"^(?=.*\d)(?=.*[A-Z])[A-Z0-9/]{3,15}$")
PARK_RE = re.compile(r"^[A-Z0-9]{1,4}-\d{4,6}$")
FREQ_MHZ_RE = re.compile(r"^\d{1,3}\.\d{1,6}$")
FREQ_KHZ_RE = re.compile(r"^\d{4,6}(\.\d{1,3})?$")
RST_RE = re.compile(r"^([1-5][1-9][1-9]?|[+-]\d{1,2})$")
TIME_RE = re.compile(r"^@(\d{4}|\d{6})$")
DATE_RE = re.compile(r"^\d{8}$")

HELP = """\
ENTRY LINE  (tokens in any order, Enter logs; case doesn't matter)
  k8ers                 log K8ERS on current band/mode, default RST
  k8ers 57              one report  = RST received
  k8ers 55 57           two reports = sent, received
  k8ers us-0008         park-to-park (add more parks for their 2-fer)
  k8ers #nice signal    everything after # is a comment
  20m  cw  14.062       alone: change band / mode / freq (sets band)
  w5rb 7.255 lsb        changes apply, then the QSO is logged
  w5rb @1342            explicit UTC time (paper-log transcription)
COMMANDS
  /undo                 remove the last QSO
  /del N  /del K8ERS    remove QSO number N, or by callsign
  /x                    export ADIF now (also done on /q)
  /park US-1,US-2       change park(s)    /op CALL   /state NM
  /date 20261003        backfill a date (needs @HHMM); /date off
  /q                    export and quit
KEYS  Up = recall last line   Esc / Ctrl-U = clear line
A duplicate is flagged; press Enter again to log it anyway.
(any key to close help)"""


def band_for(mhz):
    for name, lo, hi in BANDS:
        if lo <= mhz <= hi:
            return name
    return None


def utcnow():
    return datetime.now(timezone.utc)


def ascii_only(s):
    return s.encode("ascii", "replace").decode("ascii").replace("?", "")


# ---------------------------------------------------------------- journal
class Journal:
    """Append-only JSON-lines store, one QSO per line, fsync'd per write."""

    def __init__(self, path):
        self.path = path
        self.qsos = []
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                for line in f:
                    try:
                        self.qsos.append(json.loads(line))
                    except ValueError:
                        pass  # tolerate a half-written last line
        self.next_id = max((q["id"] for q in self.qsos), default=0) + 1

    def add(self, q):
        q["id"] = self.next_id
        self.next_id += 1
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(q, separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())
        self.qsos.append(q)
        return q

    def delete(self, qid):
        before = len(self.qsos)
        self.qsos = [q for q in self.qsos if q["id"] != qid]
        if len(self.qsos) == before:
            return False
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            for q in self.qsos:
                f.write(json.dumps(q, separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        return True


# ---------------------------------------------------------------- ADIF export
def adif_field(name, value):
    value = ascii_only(str(value))
    return "<%s:%d>%s " % (name, len(value), value) if value else ""


def adif_record(q, park):
    mode, submode, _ = MODES.get(q["mode"], (q["mode"], "", ""))
    parts = [
        adif_field("STATION_CALLSIGN", q["station"]),
        adif_field("OPERATOR", q.get("operator", "")),
        adif_field("CALL", q["call"]),
        adif_field("QSO_DATE", q["date"]),
        adif_field("TIME_ON", q["time"]),
        adif_field("BAND", q["band"]),
        adif_field("FREQ", q.get("freq", "")),
        adif_field("MODE", mode),
        adif_field("SUBMODE", submode),
        adif_field("RST_SENT", q.get("rst_s", "")),
        adif_field("RST_RCVD", q.get("rst_r", "")),
        adif_field("MY_SIG", "POTA"),
        adif_field("MY_SIG_INFO", park),
        adif_field("MY_STATE", q.get("state", "")),
    ]
    if q.get("sig_info"):
        parts += [adif_field("SIG", "POTA"), adif_field("SIG_INFO", q["sig_info"])]
    parts.append(adif_field("COMMENT", q.get("note", "")))
    return "".join(parts) + "<EOR>\n"


def export(qsos, parks=None, outdir=EXPORT_DIR):
    """One file per (station call, park, UTC date). Returns list of paths."""
    os.makedirs(outdir, exist_ok=True)
    groups = {}
    for q in qsos:
        for p in q["parks"]:
            if parks and p not in parks:
                continue
            groups.setdefault((q["station"], p, q["date"]), []).append(q)
    stamp = utcnow().strftime("%Y%m%d %H%M%S")
    header = ("potalog %s ADIF export\n" % VERSION
              + adif_field("ADIF_VER", "3.1.4")
              + adif_field("PROGRAMID", "potalog")
              + adif_field("PROGRAMVERSION", VERSION)
              + adif_field("CREATED_TIMESTAMP", stamp) + "<EOH>\n")
    paths = []
    for (station, park, date), lst in sorted(groups.items()):
        lst.sort(key=lambda q: (q["date"], q["time"], q["id"]))
        name = "%s@%s-%s.adi" % (station.replace("/", "_"), park, date)
        path = os.path.join(outdir, name)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="ascii", newline="\n") as f:
            f.write(header)
            for q in lst:
                f.write(adif_record(q, park))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        paths.append(path)
    return paths


# ---------------------------------------------------------------- logger core
class Logger:
    def __init__(self, station, parks, operator="", state="", band="20M", mode="CW"):
        self.station, self.parks = station, parks
        self.operator, self.state = operator, state
        self.band, self.mode, self.freq = band, mode, ""
        self.fixed_date = None
        self.journal = Journal(os.path.join(HOME, "%s.jsonl" % station.replace("/", "_")))
        self.msg, self.msg_alert = "73! /help for commands", False
        self.pending_dupe = None
        self.last_line = ""
        self.show_help = False
        self.restore = ""  # text to put back in the input box

    # -- helpers
    def say(self, text, alert=False):
        self.msg, self.msg_alert = text, alert

    def visible(self):
        return [q for q in self.journal.qsos if set(q["parks"]) & set(self.parks)]

    def stats(self):
        today = utcnow().strftime("%Y%m%d")
        p0 = self.parks[0]
        uniq, p2p = set(), 0
        for q in self.journal.qsos:
            if q["date"] == today and p0 in q["parks"]:
                uniq.add((q["call"], q["band"], q["mode"]))
                p2p += bool(q.get("sig_info"))
        return len(uniq), p2p

    def is_dupe(self, call, date, sig):
        cur = set(self.parks)
        return any(q["call"] == call and q["date"] == date and q["band"] == self.band
                   and q["mode"] == self.mode and q.get("sig_info", "") == sig
                   and cur & set(q["parks"]) for q in self.journal.qsos)

    # -- entry line
    def handle(self, line):
        """Process one input line. Returns False to quit."""
        raw = line.strip()
        if not raw:
            return True
        if raw.startswith("/"):
            return self.command(raw)
        self.last_line = raw

        call, rsts, p2p, t_over, note = None, [], [], None, ""
        band, mode, freq = None, None, None
        tokens = raw.split()
        for i, tok in enumerate(tokens):
            t = tok.upper()
            if tok.startswith("#"):
                note = " ".join(tokens[i:])[1:].strip()
                break
            if t in BAND_NAMES:
                band = t
            elif t in MODES:
                mode = t
            elif FREQ_MHZ_RE.match(t) or FREQ_KHZ_RE.match(t):
                mhz = float(t) / (1000.0 if FREQ_KHZ_RE.match(t) else 1.0)
                if not band_for(mhz):
                    return self.say("%s is outside the amateur bands" % tok, True) or True
                freq = mhz
            elif TIME_RE.match(t):
                t_over = t[1:]
            elif PARK_RE.match(t):
                p2p.append(t)
            elif RST_RE.match(t):
                rsts.append(t)
            elif CALL_RE.match(t):
                if call:
                    return self.say("Two callsigns? %s and %s" % (call, t), True) or True
                call = t
            else:
                return self.say("Didn't understand '%s' (/help)" % tok, True) or True

        # validate time before changing anything
        if call:
            now = utcnow()
            date = self.fixed_date or now.strftime("%Y%m%d")
            if self.fixed_date and not t_over:
                return self.say("/date is set: add @HHMM to the entry", True) or True
            hhmmss = (t_over + "00")[:6] if t_over else now.strftime("%H%M%S")
            try:
                when = datetime.strptime(date + hhmmss, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            except ValueError:
                return self.say("Bad time %s" % t_over, True) or True
            if when > now + timedelta(seconds=60):
                return self.say("That time is in the future; POTA rejects it", True) or True
            if len(rsts) > 2:
                return self.say("At most two reports (sent, rcvd)", True) or True

        # apply station changes (they persist, like FLE)
        if freq is not None:
            self.freq = ("%.6f" % freq).rstrip("0").rstrip(".")
            self.band = band_for(freq)
        if band and band != self.band:
            self.band, self.freq = band, ""
        if mode:
            self.mode = mode

        if not call:
            self.say("Now %s %s %s" % (self.band, self.mode, self.freq))
            return True

        sigs = p2p or [""]
        dupes = [s for s in sigs if self.is_dupe(call, date, s)]
        if dupes and self.pending_dupe != raw:
            self.pending_dupe = raw
            self.restore = raw
            return self.say("DUPE %s %s %s today. Enter again to log anyway." %
                            (call, self.band, self.mode), True) or True
        self.pending_dupe = None

        default = MODES.get(self.mode, ("", "", ""))[2]
        rst_s = rsts[0] if len(rsts) == 2 else default
        rst_r = rsts[-1] if rsts else default
        for s in sigs:
            self.journal.add({
                "call": call, "date": date, "time": hhmmss, "band": self.band,
                "mode": self.mode, "freq": self.freq, "rst_s": rst_s, "rst_r": rst_r,
                "sig_info": s, "parks": list(self.parks), "station": self.station,
                "operator": self.operator, "state": self.state, "note": note,
            })
        n, _ = self.stats()
        extra = " P2P " + ",".join(p2p) if p2p else ""
        self.say("Logged %s%s  (%d/10%s)" % (call, extra, n, " ACTIVATED" if n >= 10 else ""))
        return True

    def command(self, raw):
        parts = raw[1:].split()
        cmd = parts[0].lower() if parts else ""
        arg = parts[1].upper() if len(parts) > 1 else ""
        if cmd in ("q", "quit", "exit"):
            return False
        if cmd in ("h", "help", "?"):
            self.show_help = True
        elif cmd in ("x", "export"):
            paths = export(self.journal.qsos, self.parks)
            self.say("Exported %d file(s) to %s" % (len(paths), EXPORT_DIR))
        elif cmd == "undo":
            vis = self.visible()
            if vis and self.journal.delete(vis[-1]["id"]):
                self.say("Removed %s" % vis[-1]["call"])
            else:
                self.say("Nothing to undo", True)
        elif cmd == "del":
            if not arg:
                self.say("Usage: /del N  or  /del CALLSIGN", True)
            elif arg.isdigit():
                if self.journal.delete(int(arg)):
                    self.say("Removed QSO #%s" % arg)
                else:
                    self.say("No QSO #%s" % arg, True)
            else:
                hits = [q for q in self.visible() if q["call"] == arg]
                if not hits:
                    self.say("No QSO with %s at %s" % (arg, ",".join(self.parks)), True)
                elif len(hits) == 1:
                    q = hits[0]
                    self.journal.delete(q["id"])
                    self.say("Removed %s (#%d %s %s %s)" % (q["call"], q["id"], q["time"][:4],
                                                           q["band"], q["mode"]))
                else:
                    self.say("%s logged %d times: %s  -> use /del N" % (arg, len(hits), ", ".join(
                        "#%d %s %s%s" % (q["id"], q["band"], q["mode"],
                                         " " + q["sig_info"] if q.get("sig_info") else "")
                        for q in hits)), True)
        elif cmd == "park":
            parks = [p for p in arg.split(",") if p]
            if parks and all(PARK_RE.match(p) for p in parks):
                self.parks = parks
                self.say("Park(s): " + ", ".join(parks))
            else:
                self.say("Usage: /park US-1234[,US-5678]  (dash required)", True)
        elif cmd == "op":
            if not arg or CALL_RE.match(arg):
                self.operator = arg
                self.say("Operator: %s" % (arg or "(none)"))
            else:
                self.say("Bad callsign", True)
        elif cmd == "state":
            self.state = arg
            self.say("MY_STATE: %s" % (arg or "(none)"))
        elif cmd == "date":
            if arg in ("", "OFF", "NOW"):
                self.fixed_date = None
                self.say("Using live UTC date")
            elif DATE_RE.match(arg):
                self.fixed_date = arg
                self.say("Backfill date %s: add @HHMM to each entry" % arg)
            else:
                self.say("Usage: /date YYYYMMDD  or  /date off", True)
        else:
            self.say("Unknown command /%s (/help)" % cmd, True)
        return True


# ---------------------------------------------------------------- curses UI
class UI:
    def __init__(self, lg):
        self.lg = lg
        self.buf = ""

    def put(self, y, x, text, attr=0):
        h, w = self.scr.getmaxyx()
        if 0 <= y < h and x < w - 1:
            try:
                self.scr.addnstr(y, x, text, w - 1 - x, attr)
            except curses.error:
                pass

    def header(self):
        lg, (h, w) = self.lg, self.scr.getmaxyx()
        now = utcnow()
        n, p2p = lg.stats()
        left = " %s @ %s" % (lg.station, " ".join(lg.parks))
        if lg.operator:
            left += "  op " + lg.operator
        clock = "UTC %s " % now.strftime("%Y-%m-%d %H:%M:%S")
        self.put(0, 0, left.ljust(w), curses.A_REVERSE | curses.A_BOLD)
        self.put(0, max(0, w - len(clock) - 1), clock, curses.A_REVERSE | curses.A_BOLD)
        line2 = " %s  %s  %s   QSOs %d/10%s   P2P %d" % (
            lg.band, lg.mode, (lg.freq + " MHz") if lg.freq else "", n,
            " ACTIVATED" if n >= 10 else "", p2p)
        if lg.state:
            line2 += "   " + lg.state
        if lg.fixed_date:
            line2 += "   BACKFILL " + lg.fixed_date
        self.put(1, 0, line2.ljust(w), curses.A_BOLD)

    def draw(self):
        s = self.scr
        h, w = s.getmaxyx()
        s.erase()
        if h < 8 or w < 40:
            self.put(0, 0, "Terminal too small (need 40x8)")
            s.refresh()
            return
        self.header()
        s.hline(2, 0, curses.ACS_HLINE, w)
        s.hline(h - 3, 0, curses.ACS_HLINE, w)
        area = h - 6
        if self.lg.show_help:
            for i, line in enumerate(HELP.splitlines()[:area]):
                self.put(3 + i, 0, line)
        else:
            rows = self.lg.visible()[-area:]
            for i, q in enumerate(rows):
                t = "%3d %s %-10s %-4s %-4s %3s/%-3s %s %s" % (
                    q["id"], q["time"][:4], q["call"], q["band"], q["mode"],
                    q.get("rst_s", ""), q.get("rst_r", ""),
                    q.get("sig_info", ""), q.get("note", ""))
                self.put(3 + i, 0, t)
        self.put(h - 2, 0, self.lg.msg, curses.A_BOLD if self.lg.msg_alert else 0)
        self.draw_input()

    def draw_input(self):
        h, w = self.scr.getmaxyx()
        if h < 8 or w < 40:
            return
        shown = self.buf[-(w - 4):]
        self.scr.move(h - 1, 0)
        self.scr.clrtoeol()
        self.put(h - 1, 0, "> " + shown)
        self.scr.move(h - 1, min(2 + len(shown), w - 2))
        self.scr.refresh()

    def run(self, scr):
        self.scr = scr
        try:
            curses.use_default_colors()
            curses.curs_set(1)
        except curses.error:
            pass
        scr.keypad(True)
        scr.timeout(1000)  # wake once a second for the clock, otherwise idle
        self.draw()
        while True:
            try:
                ch = scr.get_wch()
            except curses.error:
                h, w = scr.getmaxyx()
                if h >= 8 and w >= 40:
                    self.header()
                    self.draw_input()
                continue
            if ch == curses.KEY_RESIZE:
                self.draw()
                continue
            if self.lg.show_help:
                self.lg.show_help = False
                self.draw()
                continue
            if ch in ("\n", "\r", curses.KEY_ENTER):
                line, self.buf = self.buf, ""
                if not self.lg.handle(line):
                    return
                self.buf, self.lg.restore = self.lg.restore, ""
                self.draw()
            elif ch in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                self.buf = self.buf[:-1]
            elif ch in ("\x1b", "\x15"):
                self.buf = ""
            elif ch == curses.KEY_UP:
                self.buf = self.lg.last_line
            elif isinstance(ch, str) and ch.isprintable() and len(self.buf) < 200:
                self.buf += ch
            self.draw_input()


# ---------------------------------------------------------------- startup
def ask(prompt, default, check, err):
    """Prompt until valid. Ctrl-C, Ctrl-D, or typing q quits cleanly."""
    while True:
        try:
            v = input("%s [%s]: " % (prompt, default) if default else "%s: " % prompt)
        except (KeyboardInterrupt, EOFError):
            print()
            sys.exit(0)
        v = v.strip().upper().replace(" ", "") or default
        if v == "Q":
            sys.exit(0)
        if check(v):
            return v
        print("  %s  (q to quit)" % err)


def main():
    ap = argparse.ArgumentParser(description="Terminal logger for POTA activators.")
    ap.add_argument("-c", "--call", help="callsign given on the air (STATION_CALLSIGN)")
    ap.add_argument("-p", "--park", help="park ref(s), comma separated: US-1234,US-5678")
    ap.add_argument("-o", "--operator", help="operator call (club/SES activations)")
    ap.add_argument("-s", "--state", help="MY_STATE for parks spanning states")
    ap.add_argument("--export", action="store_true", help="export ADIF and exit")
    a = ap.parse_args()

    os.makedirs(HOME, exist_ok=True)
    cfg = configparser.ConfigParser()
    cfg.read(CONF)
    d = cfg["last"] if cfg.has_section("last") else {}

    if a.call:
        call = a.call.upper()
    else:
        call = ask("Callsign on the air", d.get("call", ""), CALL_RE.match, "Letters, digits and / only")
    if not CALL_RE.match(call):
        sys.exit("Bad callsign: %s" % call)
    if a.park:
        parks = [p for p in a.park.upper().replace(" ", "").split(",") if p]
    else:
        parks = ask("Park ref(s), comma separated", d.get("parks", ""),
                    lambda v: v and all(PARK_RE.match(p) for p in v.split(",")),
                    "Format like US-1234 or US-1234,US-5678 (dash required)").split(",")
    if not all(PARK_RE.match(p) for p in parks):
        sys.exit("Bad park reference (format US-1234): %s" % ",".join(parks))
    op = (a.operator or "").upper()
    state = (a.state or "").upper()
    if a.call is None and a.park is None:  # interactive start: offer the extras
        op = ask("Operator, if different (Enter = none)", "", lambda v: not v or CALL_RE.match(v), "Bad call")
        state = ask("MY_STATE, if park spans states (Enter = none)", "", lambda v: True, "")

    lg = Logger(call, parks, op, state, d.get("band", "20M"), d.get("mode", "CW"))

    if a.export:
        for p in export(lg.journal.qsos, parks):
            print(p)
        return

    os.environ.setdefault("ESCDELAY", "25")
    try:
        curses.wrapper(UI(lg).run)
    except KeyboardInterrupt:
        pass  # every QSO is already on disk
    finally:
        cfg["last"] = {"call": call, "parks": ",".join(lg.parks), "band": lg.band, "mode": lg.mode}
        with open(CONF, "w") as f:
            cfg.write(f)
        paths = export(lg.journal.qsos, lg.parks)
        n, _ = lg.stats()
        print("%d QSO(s) today at %s. ADIF files ready to upload:" % (n, lg.parks[0]))
        for p in paths:
            print("  " + p)


if __name__ == "__main__":
    main()
