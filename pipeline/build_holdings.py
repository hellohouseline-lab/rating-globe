#!/usr/bin/env python3
"""Build site/data/holdings.json from FIDE's monthly standard rating lists.

For every month from START to the newest published list it downloads the
standard list, totals it per federation, and compares it with the month before
to say where each federation's change in rating points came from:

  played   rating change of players active under the same flag in both months
  oneoff   the March 2024 adjustment (only in the 2024-03 list)
  enter    players new to the list
  back     players who were inactive last month and are active now
  exit     players who went inactive or left the list
  tin/tout players who changed federation

The parts always add up to the change in the federation's total, and the script
stops if they do not. Only aggregates are written; no player rows are kept.

Standard library only. Run:  python pipeline/build_holdings.py --out site/data
"""
import argparse
import datetime
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

BASE = "https://ratings.fide.com/download"
START = "2023-12"
SCHEMA = 2
FLOOR = 1400
ADJUST_MONTH = "2024-03"  # FIDE added 0.40 x (2000 - rating) to every standard rating under 2000
MON = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
STOCK = ["rated", "active", "sum", "above", "top", "k40", "games"]
FLOW = ["played", "oneoff", "enter", "back", "exit", "tin", "tout"]


def month_range(start, end):
    y, m = map(int, start.split("-"))
    ey, em = map(int, end.split("-"))
    out = []
    while (y, m) <= (ey, em):
        out.append(f"{y}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def urls_for(base, month):
    y, m = month.split("-")
    stem = f"standard_{MON[int(m) - 1]}{y[2:]}frl"
    return [(f"{base}/{stem}_xml.zip", "xml"), (f"{base}/{stem}.zip", "txt")]


def download(url, agent, pause):
    """Return the bytes at url, or None if the server says it does not exist."""
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": agent})
            with urllib.request.urlopen(req, timeout=180) as r:
                data = r.read()
            time.sleep(pause)
            return data
        except urllib.error.HTTPError as e:
            if e.code in (403, 404, 410):
                return None
            err = e
        except Exception as e:  # network trouble: wait and retry
            err = e
        time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"could not download {url}: {err}")


def parse_xml(fh):
    """Yield (id, federation, rating, games, k, flag) from a FIDE XML list."""
    ctx = ET.iterparse(fh, events=("start", "end"))
    _, root = next(ctx)
    for ev, el in ctx:
        if ev != "end" or el.tag.lower() != "player":
            continue
        f = {c.tag.lower(): (c.text or "").strip() for c in el}
        try:
            pid = int(f.get("fideid") or 0)
            rating = int(f.get("rating") or f.get("srtng") or 0)
        except ValueError:
            pid = rating = 0
        if pid and rating:
            yield (pid, (f.get("country") or f.get("fed") or "").upper(), rating,
                   _int(f.get("games") or f.get("sgm")), _int(f.get("k") or f.get("sk")), (f.get("flag") or "").lower())
        root.clear()


def parse_txt(fh):
    """Yield the same tuples from the fixed-width TXT list, using the header for column positions."""
    lines = io.TextIOWrapper(fh, encoding="utf-8", errors="replace")
    header = next(lines).rstrip("\n")
    low = header.lower()

    def col(name, after=0):
        i = low.find(name, after)
        if i < 0:
            raise RuntimeError(f"TXT list has no '{name}' column: {header!r}")
        return i

    c_fed, c_sex = col("fed"), col("sex")
    c_foa = col("foa")
    # the rating column is the first header word after FOA (it is named after the month, e.g. DEC26, or SRtng)
    rest = low[c_foa + 3:]
    c_rat = c_foa + 3 + (len(rest) - len(rest.lstrip()))
    c_gms = col("gms", c_rat)
    c_k = c_gms + 3 + (len(low[c_gms + 3:]) - len(low[c_gms + 3:].lstrip()))
    c_bday = col("b-day", c_k)
    c_flag = col("flag", c_bday)
    for line in lines:
        try:
            pid = int(line[:c_fed].split()[0])
        except (ValueError, IndexError):
            continue
        rating = _int(line[c_foa + 3:c_gms].split()[0] if line[c_foa + 3:c_gms].split() else "0")
        if not rating:
            continue
        yield (pid, line[c_fed:c_sex].strip().upper(), rating, _int(line[c_gms:c_k].strip()),
               _int(line[c_k:c_bday].strip()), line[c_flag:].strip().lower())


def _int(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return 0


def load_month(base, month, agent, pause, log):
    """Return {player id: (federation, rating, active, k, games)} or None if the list is not published."""
    for url, kind in urls_for(base, month):
        blob = download(url, agent, pause)
        if blob is None:
            continue
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            name = max(z.namelist(), key=lambda n: z.getinfo(n).file_size)
            with z.open(name) as fh:
                rows = parse_xml(fh) if kind == "xml" else parse_txt(fh)
                players = {pid: (fed, rating, "i" not in flag, k, games) for pid, fed, rating, games, k, flag in rows if fed}
        if len(players) < 50000 and base == BASE:
            raise RuntimeError(f"{month}: only {len(players)} players parsed from {url}; the file format may have changed")
        log(f"{month}: {len(players):,} rated players from {url.rsplit('/', 1)[1]} ({len(blob) / 1e6:.1f} MB)")
        return players
    return None


def stock(players):
    out = {}
    for fed, rating, active, k, games in players.values():
        s = out.get(fed)
        if s is None:
            s = out[fed] = dict.fromkeys(STOCK, 0)
        s["rated"] += 1
        if active:
            s["active"] += 1
            s["sum"] += rating
            s["above"] += max(0, rating - FLOOR)
            s["games"] += games
            if rating > s["top"]:
                s["top"] = rating
            if k == 40:
                s["k40"] += 1
    return out


def flow(prev, cur, month):
    """Split each federation's change in active rating points between two lists."""
    out = {}

    def add(fed, key, v):
        f = out.get(fed)
        if f is None:
            f = out[fed] = dict.fromkeys(FLOW, 0)
        f[key] += v

    for pid, (fed, rating, active, _k, _g) in cur.items():
        if not active:
            continue
        old = prev.get(pid)
        if old is None:
            add(fed, "enter", rating)
        elif old[0] != fed:
            add(fed, "tin", rating)
        elif not old[2]:
            add(fed, "back", rating)
        else:
            delta = rating - old[1]
            one = 0
            if month == ADJUST_MONTH and rating < 2000:
                # new = r + 0.4 x (2000 - r), so the adjustment is (2000 - new) x 2/3
                one = round((2000 - rating) * 2 / 3)
            add(fed, "oneoff", one)
            add(fed, "played", delta - one)
    for pid, (fed, rating, active, _k, _g) in prev.items():
        if not active:
            continue
        new = cur.get(pid)
        if new is None or (new[0] == fed and not new[2]):
            add(fed, "exit", -rating)
        elif new[0] != fed:
            add(fed, "tout", -rating)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="site/data")
    ap.add_argument("--base-url", default=BASE)
    ap.add_argument("--start", default=START)
    ap.add_argument("--end", default=datetime.date.today().strftime("%Y-%m"))
    ap.add_argument("--pause", type=float, default=3.0, help="seconds to wait after each download")
    ap.add_argument("--rebuild", action="store_true")
    a = ap.parse_args()
    log = lambda s: print(s, flush=True)
    repo = os.environ.get("GITHUB_REPOSITORY", "rating-globe")
    agent = f"rating-globe/1.0 (+https://github.com/{repo}; monthly federation totals)"
    path = os.path.join(a.out, "holdings.json")

    data = None
    if os.path.exists(path) and not a.rebuild:
        with open(path) as fh:
            data = json.load(fh)
        if data.get("schema") != SCHEMA or not data.get("months") or data["months"][0] != a.start:
            data = None
    if data is None:
        data = {"schema": SCHEMA, "months": [], "feds": {}}

    todo = [m for m in month_range(a.start, a.end) if m not in data["months"]]
    if not todo:
        log("holdings.json already has every month up to " + a.end)
        return 0
    prev = None
    if data["months"]:
        prev = load_month(a.base_url, data["months"][-1], agent, a.pause, log)
        if prev is None:
            raise RuntimeError("the last stored month is no longer downloadable; run with --rebuild")
    added = 0
    for month in todo:
        cur = load_month(a.base_url, month, agent, a.pause, log)
        if cur is None:
            log(f"{month}: not published yet, stopping here")
            break
        n = len(data["months"])
        st = stock(cur)
        fl = flow(prev, cur, month) if prev is not None else {}
        if prev is not None:
            before = stock(prev)
            for fed in set(st) | set(before) | set(fl):
                change = st.get(fed, {}).get("sum", 0) - before.get(fed, {}).get("sum", 0)
                parts = sum(fl.get(fed, {}).values())
                if change != parts:
                    raise RuntimeError(f"{month} {fed}: parts add to {parts}, total changed by {change}")
        for fed in set(st) | set(fl) | set(data["feds"]):
            rec = data["feds"].setdefault(fed, {})
            for key in STOCK:
                rec.setdefault(key, [0] * n)
                rec[key].append(st.get(fed, {}).get(key, 0))
            for key in FLOW:
                rec.setdefault(key, [0] * max(0, n - 1))
                if n:
                    rec[key].append(fl.get(fed, {}).get(key, 0))
        data["months"].append(month)
        prev = cur
        added += 1
    if added:
        data["generated"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        data["source"] = "FIDE monthly standard rating lists, ratings.fide.com"
        os.makedirs(a.out, exist_ok=True)
        with open(path + ".tmp", "w") as fh:
            json.dump(data, fh, separators=(",", ":"))
        os.replace(path + ".tmp", path)
        log(f"wrote {path}: {len(data['months'])} months, {len(data['feds'])} federations, {os.path.getsize(path) / 1e3:.0f} kB")
    else:
        log("nothing new to add")
    return 0


if __name__ == "__main__":
    sys.exit(main())
