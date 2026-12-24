#!/usr/bin/env python3
"""Build site/data/flows.json from Lichess's monthly broadcast files.

Lichess relays over-the-board tournaments and publishes every relayed game once
a month (database.lichess.org/broadcast, CC BY-SA 4.0). For each classical game
between two players on FIDE's standard list this works out both rating changes
from FIDE's own rules (table 8.1.2, the 400-point rule, each player's K-factor).

  flows    for each game, the smaller of the two changes passes from the loser's
           federation to the winner's. Any extra is created or removed by a
           K-factor gap and is never drawn. Games inside one federation move
           nothing between countries and are only counted.
  between  each federation's own rating change from games against foreigners

This is part of FIDE play, not all of it: only relayed games are here. Games
played in month M are booked to the list of month M+1. Events that list does not
include are held over and tried once more against the list of M+2, because FIDE
rates an event after it ends; events on neither list are left out. So are games
whose result clearly disagrees with FIDE's list. Only federation totals are written; no player names or IDs are saved.

Needs Python 3.14 or newer (zstd). Standard library only.
  python pipeline/build_broadcast_flows.py --month 2026-11
  python pipeline/build_broadcast_flows.py --from 2025-12 --month 2026-11   several months in a row
  python pipeline/build_broadcast_flows.py --latest   whatever is missing, up to last month; does nothing until
                                                      both Lichess's games and FIDE's list are out (the monthly job)
It always reads one month more at the start, for the events that ran on from it.
"""
import argparse
import bisect
import collections
import datetime
import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_holdings as lists  # noqa: E402

AGENT = {"User-Agent": "rating-globe/1.0 (monthly federation totals)"}
SOURCE = "https://database.lichess.org/broadcast/lichess_db_broadcast_{month}.pgn.zst"
# FIDE table 8.1.2: the largest difference that still gives .50, .51, .52 ... .99
TABLE = [3, 10, 17, 25, 32, 39, 46, 53, 61, 68, 76, 83, 91, 98, 106, 113, 121, 129, 137, 145, 153, 162, 170, 179, 188,
         197, 206, 215, 225, 235, 245, 256, 267, 278, 290, 302, 315, 328, 344, 357, 374, 391, 411, 432, 456, 484, 517, 559, 619, 735]
POINTS = {"1-0": 1.0, "0-1": 0.0, "1/2-1/2": 0.5}
TAG = re.compile(r'^\[(\w+) "(.*)"\]\s*$')


def capped(rating, start):
    """Whether FIDE counts a difference above 400 as 400 for this player, in a tournament that began on this date."""
    return start < "2025-10-01" or rating < 2650  # since October 2025 players rated 2650 or more are not covered


def expected(rating, opponent, cap=None):
    """FIDE's scoring probability for one player. cap: apply the 400-point rule (default: today's rule)."""
    d = rating - opponent
    if cap or (cap is None and rating < 2650):
        d = max(-400, min(400, d))
    p = (50 + bisect.bisect_left(TABLE, abs(d))) / 100
    return p if d >= 0 else round(1 - p, 2)


def games(stream):
    """Yield (tags, movetext) for every game in a PGN text stream."""
    tags, moves = {}, []
    for line in stream:
        m = TAG.match(line)
        if m:
            if moves:
                yield tags, " ".join(moves)
                tags, moves = {}, []
            tags[m[1]] = m[2]
        elif line.strip():
            moves.append(line.strip())
    if tags:
        yield tags, " ".join(moves)


def minutes_for_60(tc):
    """Minutes each player gets for 60 moves, from the many ways organisers write a time control."""
    t = (tc or "").strip().lower()
    if not t or t in ("-", "?"):
        return None
    m = re.fullmatch(r"(\d+)(?:\s*\+\s*(\d+))?", t)
    if m:  # 90+30 is minutes, 5400+30 is seconds
        base, inc = int(m[1]), int(m[2] or 0)
        return (base / 60 if base >= 180 else base) + inc
    m = re.fullmatch(r"(\d):(\d\d):(\d\d)", t)
    if m:  # 1:30:30 is 1h30 plus 30 seconds a move
        return int(m[1]) * 60 + int(m[2]) + int(m[3])
    if re.fullmatch(r"(?:\d+/)?\d+(?::(?:\d+/)?\d+)*(?:\+\d+)?", t):  # PGN form, 40/6600:1800+30
        body, _, inc = t.partition("+")
        return sum(int(p.split("/")[-1]) for p in body.split(":")) / 60 + int(inc or 0)
    t = re.sub(r"\d+\s*moves?|move\s*\d+|/\s*\d+\s*m\b", " ", t)
    inc = re.search(r"(\d+)\s*(?:''|\"|”|″|s\b|se[cg])", t)
    if inc:
        t = t[:inc.start()] + " " + t[inc.end():]
    mins = [int(x) for x in re.findall(r"(\d+)\s*(?:m\b|min|'|’|′)", t)]
    hours = [int(x) for x in re.findall(r"(\d+)\s*(?:h\b|hour)", t)]
    if not mins and not hours:
        return None
    return sum(mins) + 60 * sum(hours) + (int(inc[1]) if inc else 0)


def is_classical(tags, moves):
    """True, False, or None when nothing in the game says."""
    name = " ".join(tags.get(k, "") for k in ("BroadcastName", "Event")).lower()
    if re.search(r"\b(rapid|blitz|bullet|r[a\u00e1]pid[ao]s?|rapide|schnellschach|armageddon|tie-?breaks?)\b", name):
        return False
    # single readings are sometimes wrong, so take the highest of both players' first few
    clocks = [int(h) * 60 + int(m) for h, m in re.findall(r"%clk (\d+):(\d\d):\d\d", moves[:1500])[:12]]
    top = max(clocks) if clocks else None
    mins = minutes_for_60(tags.get("TimeControl"))
    if top is not None and top >= 50:  # a long starting clock outweighs a short label, but 50+5 is 55 minutes
        return not (mins is not None and 50 <= mins < 60)
    if mins is not None:
        # a label can be left over from another event: clocks that never get near it win
        return mins >= 60 and not (top is not None and top < 25)
    if top is None:
        return None
    return False if top < 30 else None


def plies(moves):
    """The bare moves, without comments, numbers or the result."""
    t = re.sub(r"\{[^}]*\}|\([^)]*\)|\$\d+", " ", moves)
    return [w for w in re.sub(r"\d+\.+", " ", t).split() if w not in ("1-0", "0-1", "1/2-1/2", "*")]


def same_game(a, b):
    """Two relays of one game: one is the start of the other, or they differ only in the last moves."""
    n = min(len(a), len(b))
    return a[:n] == b[:n] or (n >= 20 and a[:20] == b[:20] and abs(len(a) - len(b)) <= 4)


def candidates(stream, players, why, first_day):
    """Classical games between two players on the list, each once."""
    kept, unsure, known = [], [], collections.defaultdict(collections.Counter)
    for tags, moves in games(stream):
        why["all games"] += 1
        res = POINTS.get(tags.get("Result"))
        if tags.get("Variant", "Standard") != "Standard" or "FEN" in tags:
            why["variant or set position"] += 1
            continue
        if "BOT" in (tags.get("WhiteTitle"), tags.get("BlackTitle")):
            why["engine"] += 1
            continue
        if res is None:
            why["no result"] += 1
            continue
        cl, event = is_classical(tags, moves), tags.get("BroadcastName") or tags.get("Event")
        known[event][cl] += 1
        if cl is False:
            why["rapid or blitz"] += 1
            continue
        p = plies(moves)
        if len(p) < 3 and (res != 0.5 or not p):  # forfeits are stored with no moves, or one dummy move
            why["forfeit or no moves"] += 1
            continue
        if p[-1].endswith("#") and res != len(p) % 2:
            why["result contradicts checkmate"] += 1
            continue
        date = tags.get("Date", "").replace(".", "-")
        if re.fullmatch(r"\d{4}-\d\d-\d\d", date) and date < first_day:
            why["dated long before this month"] += 1
            continue
        w, b = lists._int(tags.get("WhiteFideId")), lists._int(tags.get("BlackFideId"))
        if not w or not b or w == b:
            why["FIDE ID missing"] += 1
            continue
        if w not in players or b not in players:
            why["a player has no standard rating"] += 1
            continue
        (kept if cl else unsure).append({"w": w, "b": b, "res": res, "event": event, "date": date, "p": p})
    for g in unsure:  # nothing in the game says, but every other game of the event is classical
        k = known[g["event"]]
        if k[True] >= 5 and not k[False]:
            kept.append(g)
        else:
            why["time control unknown"] += 1
    pairs, out = collections.defaultdict(list), []
    for g in sorted(kept, key=lambda g: -len(g["p"])):  # keep the longest copy
        mine = pairs[(g["w"], g["b"], g["res"])]
        if any(same_game(g["p"], o["p"]) for o in mine):
            why["same game relayed twice"] += 1
            continue
        mine.append(g)
        out.append(g)
    return out


def late_events(found, after):
    """Events that FIDE's list does not include, judged by its count of each player's games."""
    n = collections.Counter(p for g in found for p in (g["w"], g["b"]))
    slots = collections.defaultdict(collections.Counter)
    for g in found:
        slots[g["event"]].update((g["w"], g["b"]))
    late = set()
    while True:  # take out the least likely event, then count again: its players' other events may now fit
        worst, share = None, .5
        for e, c in slots.items():
            if e not in late:
                x = sum(k for p, k in c.items() if (after[p][4] if p in after else 0) < n[p]) / sum(c.values())
                if x > share or (x == share and worst and sum(c.values()) > sum(slots[worst].values())):
                    worst, share = e, x
        if worst is None:
            return late
        late.add(worst)
        n.subtract(slots[worst])


def running_on(found, ahead, after, after2):
    """Events that go on into the next month and that FIDE rated in one piece on the list after next."""
    first, last = {}, {}
    now, later = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter)
    for g in found:
        now[g["event"]].update((g["w"], g["b"]))
        last[g["event"]] = max(last.get(g["event"], ""), g["date"])
    for g in ahead:
        if g["event"] in now:
            later[g["event"]].update((g["w"], g["b"]))
            first[g["event"]] = min(first.get(g["event"], "9999"), g["date"])
    out = set()
    for e, c in later.items():
        try:
            gap = (datetime.date.fromisoformat(first[e]) - datetime.date.fromisoformat(last[e])).days
        except ValueError:
            continue
        both = [(now[e][p], c[p], after[p][4] if p in after else 0, after2[p][4] if p in after2 else 0) for p in c if p in now[e]]
        if gap > 7 or not both:
            continue
        whole = sum(y >= a + b for a, b, x, y in both), sum(y == a + b for a, b, x, y in both)
        split = sum(x >= a and y >= b for a, b, x, y in both), sum(x == a and y == b for a, b, x, y in both)
        if whole[0] >= .9 * len(both) and whole > split:
            out.add(e)
    return out


def prepare(stream, players, month=None):
    """(counts of what was left out, usable games) of one month."""
    why = collections.Counter()
    return why, candidates(stream, players, why, f"{prev_month(month)}-01" if month else "")


def collect(games_in, players, after=None, month=None, carried=(), earlier=None, previous=(), ahead=(), after2=None):
    """Work out one month. players and after are FIDE's lists for this month and the next;
    carried is the "held" list of the month before: games of events FIDE had not rated yet;
    earlier is FIDE's list for that month, used for the rest of those events; previous is the "used"
    list of the month before, to spot repeats; ahead is next month's games and after2 the list after next."""
    why, found = games_in if isinstance(games_in, tuple) else prepare(games_in, players, month)
    why, stats, found = collections.Counter(why), collections.Counter(), [dict(g) for g in found]
    old = collections.defaultdict(list)
    for g in previous:
        old[(g["w"], g["b"], g["res"])].append(g["p"])
    n = len(found)
    found = [g for g in found if not any(len(q) >= 10 and same_game(g["p"], q) for q in old[(g["w"], g["b"], g["res"])])]
    why["already counted last month"] = n - len(found)
    running = {g["event"] for g in carried} if earlier else set()
    for g in found:  # the ratings, K-factors and flags when the event began
        now = g["event"] not in running
        g["W"], g["B"] = (players[p] if now or p not in earlier or not earlier[p][1] else earlier[p] for p in (g["w"], g["b"]))
    seen = collections.defaultdict(list)
    for g in found:
        seen[(g["w"], g["b"], g["res"])].append(g["p"])
    carried = [dict(g, old=True) for g in carried if g["w"] in players and g["b"] in players
               and not any(same_game(g["p"], q) for q in seen[(g["w"], g["b"], g["res"])])]
    found += carried
    held = []
    if after is not None:
        late = running_on([g for g in found if not g.get("old")], ahead, after, after2) if ahead and after2 else set()
        stats["events held because they run on"] = len(late)
        late |= late_events([g for g in found if g["event"] not in late], after)
        held = [g for g in found if g["event"] in late and not g.get("old")]
        why["event not on FIDE's next list, held over"] = len(held)
        why["held over before and still not rated"] = sum(g["event"] in late for g in found) - len(held)
        found = [g for g in found if g["event"] not in late]
    count = collections.Counter(p for g in found for p in (g["w"], g["b"]))
    begun = {}
    for g in [*previous, *found]:
        if g["date"][:4].isdigit():
            begun[g["event"]] = min(begun.get(g["event"], "9999"), g["date"])
    biggest = {}  # until February 2024 only the favourite got the 400-point rule, once a tournament, for the largest gap
    for i, g in enumerate(found):
        for pid, me, you in ((g["w"], g["W"], g["B"]), (g["b"], g["B"], g["W"])):
            gap = me[1] - you[1]
            if gap > 400 and gap > biggest.get((g["event"], pid), (0,))[0]:
                biggest[g["event"], pid] = gap, i
    per = {}
    for i, g in enumerate(found):
        g["d"], start = [], begun.get(g["event"], f"{month}-15" if month else "9999")
        for pid, me, you, pts in ((g["w"], g["W"], g["B"], g["res"]), (g["b"], g["B"], g["W"], 1 - g["res"])):
            cap = capped(me[1], start)
            if start < "2024-03-01":  # and the underdog never did
                cap = biggest.get((g["event"], pid), (0, None))[1] == i
            total = max(count[pid], after[pid][4] if after and pid in after else 0)
            k = min(me[3], 700 // total)  # K x games may not pass 700
            change = k * (pts - expected(me[1], you[1], cap))
            g["d"].append(change)
            r = per.setdefault(pid, [0.0, 0, k])
            r[0] += change
            r[1] += 1
    off = {} if after is None else check(per, players, after, month and next_month(month))
    flows, between, used = collections.Counter(), collections.defaultdict(float), []
    for g in found:
        if wrong_result(g, off, per):
            why["result disagrees with FIDE for both players"] += 1
            continue
        why["used"] += 1
        used.append(g)
        stats["held over from the month before"] += bool(g.get("old"))
        a, z = g["W"][0], g["B"][0]
        if a == z:
            stats["inside one federation"] += 1
            continue
        stats["between federations"] += 1
        gw, gb = g["d"]
        between[a] += gw
        between[z] += gb
        if gw * gb < 0:
            flows[(z, a) if gw > 0 else (a, z)] += min(abs(gw), abs(gb))
    return {"why": why, "flows": flows, "between": between, "per": per, "stats": stats, "off": off, "held": held, "used": used}


def check(per, before, after, listed=None):
    """{player: FIDE's change minus ours}, for players whose every rated game that month was relayed."""
    out = {}
    for p, (pts, n, _k) in per.items():
        if p in after and after[p][4] == n:
            new = after[p][1]
            if listed == lists.ADJUST_MONTH and new < 2000:  # undo the one-off rise that FIDE applied after the games
                mine = whole(before[p][1] + pts)
                new = before[p][1] + pts + (new - whole(mine + .4 * (2000 - mine))) / .6
            out[p] = (new - before[p][1]) - pts
    return out


def whole(x):
    """Round to a whole number, halves away from zero, as FIDE does."""
    return int(x + .5)


def wrong_result(g, off, per):
    """FIDE's list says both players scored half a point or a point differently, in opposite directions."""
    if g["w"] not in off or g["b"] not in off:
        return False
    x, y = off[g["w"]] / per[g["w"]][2], off[g["b"]] / per[g["b"]][2]
    slack = max(0.03, 0.6 / per[g["w"]][2], 0.6 / per[g["b"]][2])
    return any(abs(x - s * v) <= slack and abs(y + s * v) <= slack for v in (.5, 1) for s in (1, -1))


def net(flows):
    """[[from, to, points]] with opposite directions cancelled, largest first."""
    out = []
    for a, b in {tuple(sorted(k)) for k in flows}:
        p = flows[(a, b)] - flows[(b, a)]
        if round(abs(p)) >= 1:
            out.append([a, b, round(p)] if p > 0 else [b, a, round(-p)])
    return sorted(out, key=lambda r: (-r[2], r[0], r[1]))


def both_ways(flows):
    """[[a, b, points a gave b, points b gave a]] before opposite directions are cancelled, largest first."""
    out = []
    for a, b in {tuple(sorted(k)) for k in flows}:
        x, y = round(flows[(a, b)]), round(flows[(b, a)])
        if x or y:
            out.append([a, b, x, y])
    return sorted(out, key=lambda r: (-r[2] - r[3], r[0], r[1]))


def prev_month(m):
    y, n = map(int, m.split("-"))
    return f"{y - (n == 1)}-{(n - 2) % 12 + 1:02d}"


def next_month(m):
    y, n = map(int, m.split("-"))
    return f"{y + n // 12}-{n % 12 + 1:02d}"


def fetch(url, dest):
    req = urllib.request.Request(url, headers=AGENT)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=180) as r, open(dest, "wb") as fh:
                size = 0
                while chunk := r.read(1 << 20):
                    size += fh.write(chunk)
                if size != int(r.headers.get("Content-Length") or size):
                    raise OSError(f"{url}: cut short at {size} bytes")
            return
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == 3:  # refused or missing: do not ask again
                raise
        except OSError:
            if attempt == 3:
                raise
        time.sleep(10 * (attempt + 1))


def published(url):
    """Whether a file is there yet. Anything but a plain yes or "not found" is an error."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT, method="HEAD"), timeout=60):
            return True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise


def missing(booked, today):
    """(first, last) month of games to work out, or None when every list up to this month's is done.
    booked: the lists already in flows.json. The newest of them is redone, now that its late events can be settled."""
    last = prev_month(today.strftime("%Y-%m"))
    if not booked or max(booked) >= next_month(last):
        return None
    return prev_month(max(booked)), last


def load(path_or_none, month):
    if path_or_none and not os.path.exists(path_or_none):
        return None
    if path_or_none:
        import zipfile
        with zipfile.ZipFile(path_or_none) as z, z.open(z.namelist()[0]) as fh:
            return {p: (f, r, "i" not in fl, k, g) for p, f, r, g, k, fl in lists.parse_xml(fh) if f}
    return lists.load_month(lists.BASE, month, "rating-globe/1.0 (monthly federation totals)", 3, print)


def open_games(path):
    if path.endswith(".zst"):
        from compression import zstd
        raw = zstd.open(path, "rb")
    else:
        raw = open(path, "rb")
    return io.TextIOWrapper(raw, encoding="utf-8", errors="replace")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--month", help="month the games were played, e.g. 2026-11")
    ap.add_argument("--from", dest="first", help="start at this month and work up to --month (default: the month before, whose events may only now be settled)")
    ap.add_argument("--latest", action="store_true", help="work out which months are missing and add them if their sources are out")
    ap.add_argument("--games-dir", help="folder with YYYY-MM.pgn.zst files, instead of downloading")
    ap.add_argument("--lists-dir", help="folder with FIDE's XML lists as YYYY-MM.zip, instead of downloading")
    ap.add_argument("--min-games", type=int, default=1000, help="refuse to write a month with fewer usable games")
    ap.add_argument("--min-match", type=float, default=.6, help="refuse to write if a smaller share of checked players match FIDE exactly")
    ap.add_argument("--out", default="site/data/flows.json")
    a = ap.parse_args()
    if bool(a.month) == a.latest:
        ap.error("give either --month or --latest")

    def players(month):
        return load(a.lists_dir and os.path.join(a.lists_dir, month + ".zip"), month)

    data = {"flows": {}, "coverage": {}, "between": {}, "gross": {}}
    if os.path.exists(a.out):
        with open(a.out) as fh:
            old = json.load(fh)
        if old.get("method") == "broadcast-games":
            data.update(old)
    if a.latest:
        todo = missing(data["flows"], datetime.date.today())
        if not todo:
            print("flows.json already has every month")
            return 0
        a.first, a.month = todo
        sources = [SOURCE.format(month=a.month), lists.urls_for(lists.BASE, next_month(a.month))[0][0]]
        late = [u for u in sources if not published(u)]
        if late:
            print("not published yet, trying again on the next run: " + ", ".join(late))
            return 0
        print(f"adding games of {a.first} to {a.month}")
    first = a.first or prev_month(a.month)
    if first > a.month:
        ap.error("--from is after --month")

    def read(month, listed):
        """Usable games of a month, or None if Lichess has not published it yet."""
        with tempfile.TemporaryDirectory() as tmp:
            path = a.games_dir and os.path.join(a.games_dir, month + ".pgn.zst")
            if path and not os.path.exists(path):
                return None
            if not path:
                path = os.path.join(tmp, "games.pgn.zst")
                try:
                    fetch(SOURCE.format(month=month), path)
                except urllib.error.HTTPError as e:
                    if e.code == 404:
                        return None
                    raise
            with open_games(path) as fh:
                return prepare(fh, listed, month)

    month, earlier, held, previous, report = prev_month(first), None, [], [], []  # one month early, for events that ran on
    before, after = players(month), players(next_month(month))
    if before is None:
        raise RuntimeError(f"no FIDE list for {month}")
    now = read(month, before)
    while month <= a.month:
        booked, skip = next_month(month), month < first
        if now is None:
            raise RuntimeError(f"no games file for {month}")
        after2 = players(next_month(booked)) if after else None
        ahead = read(booked, after) if after2 else None
        r = collect(now, before, after, month, held, earlier, previous, ahead[1] if ahead else (), after2)
        held, previous = r["held"], r["used"]
        print(f"== games of {month}, FIDE list {booked}" + (" (lead-in only)" if skip else ""))
        for k, v in r["why"].items():
            print(f"{v:7,}  {k}")
        for k, v in r["stats"].items():
            print(f"{v:7,}    {k}")
        used, total = r["why"]["used"], None
        if used < a.min_games:
            raise RuntimeError(f"only {used} usable games in {month}: nothing written")
        if after:
            # games of players on both lists; first ratings are counted differently by FIDE
            total = sum(p[4] for i, p in after.items() if i in before) / 2
            off = r["off"].values()
            exact = sum(abs(x) <= .501 for x in off) / max(len(off), 1)
            print(f"used {used:,} of about {total:,.0f} games on FIDE's {booked} list: about {used / total:.0%}")
            print(f"check: {len(off):,} players had every rated game relayed; {exact:.1%} match FIDE's published change exactly")
            if len(off) >= 200 and exact < a.min_match:
                raise RuntimeError(f"only {exact:.1%} match on the {booked} list: nothing written")
        else:
            exact = None
            print(f"no FIDE list for {booked} yet: events cannot be checked against it")
        if not skip:
            data["flows"][booked] = net(r["flows"])
            data["gross"][booked] = both_ways(r["flows"])
            data["coverage"][booked] = {"games": used, "between": r["stats"]["between federations"], "fide_games": round(total) if total else None}
            data["between"][booked] = {f: round(v) for f, v in sorted(r["between"].items())}
            report.append((booked, used, r["stats"]["between federations"], total and used / total, len(r["off"]), exact))
        if month < a.month and after is None:
            raise RuntimeError(f"no FIDE list for {booked}")
        if month < a.month and ahead is None:
            ahead = read(booked, after)
        earlier, before, after, now, month = before, after, after2, ahead, booked
    data.update(method="broadcast-games", generated=datetime.date.today().isoformat(), licence="CC BY-SA 4.0",
                source="Lichess broadcast games, database.lichess.org, CC BY-SA 4.0, combined with FIDE's standard rating lists")
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out + ".tmp", "w") as fh:
        json.dump(data, fh, separators=(",", ":"), sort_keys=True)
    os.replace(a.out + ".tmp", a.out)
    print("\nlist      games  between  share  checked  exact")
    for b, u, w, sh, n, ex in report:
        print(f"{b} {u:7,} {w:8,} {'' if sh is None else format(sh, '6.1%'):>6} {n:8,} {'' if ex is None else format(ex, '6.1%'):>6}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
