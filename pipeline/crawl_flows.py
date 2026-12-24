#!/usr/bin/env python3
"""Build site/data/flows.json from FIDE's tournament reports.

Up to two requests per tournament: the information page says whether it was
rated as standard, rapid or blitz, and the report, fetched only for standard
events, lists every player's federation and rating change (K included). The
tournament list says which country hosted it. From that:

  places  exact: points each federation won or lost at home and abroad
  flows   estimated: inside each event, points lost by some federations are
          shared among the federations that gained, in proportion to the gains.
          Any excess of gains over losses (or the reverse) is K-factor creation
          and is never drawn as a transfer.

Only per-event federation totals are cached (pipeline/cache/events.jsonl).
No player names or IDs are saved. Safe to stop and restart: finished events are
never fetched again. Stops at once if FIDE answers 401, 403 or 429.

  python pipeline/crawl_flows.py --from 2026-12 --to 2026-12 --countries ESP
"""
import argparse
import collections
import html.parser
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://ratings.fide.com"
# Checked live on 2026-12-23. Rows are [event code, name, city, pairing system, start, received, ...].
# The fourth field is the pairing system (s Swiss, r round robin, t team), not the time control.
LIST_PATH = "/a_tournaments.php?country={country}&period={period}"
# {"num1": events, "frl_publish": "2026-12-01"} per rating period for one federation.
PANEL_PATH = "/a_tournaments_panel.php?country={country}&periods_tab=1"
INFO_PATH = "/tournament_information.phtml?event={event}"
REPORT_PATH = "/report.phtml?event={event}"
CACHE = "pipeline/cache"


class Blocked(Exception):
    pass


class BadPage(Exception):
    pass


class Client:
    def __init__(self, base, delay, limit):
        self.base, self.delay, self.limit, self.count, self.bad = base, delay, limit, 0, 0
        repo = os.environ.get("GITHUB_REPOSITORY", "hellohouseline-lab/rating-globe")
        self.agent = f"rating-globe/1.0 (+https://github.com/{repo})"

    def get_checked(self, path, ok):
        """Fetch a page and insist that ok(body) holds.

        FIDE sometimes answers 200 with an empty page, or with a different
        event's page. Wait longer each time and ask again; never accept it.
        """
        for wait in (5, 15, 30, None):
            body = self.get(path)
            if ok(body):
                return body
            self.bad += 1
            if wait is not None:
                time.sleep(wait if self.delay else 0)
        raise BadPage(path)

    def get(self, path):
        if self.limit and self.count >= self.limit:
            raise Blocked(f"reached --max-requests {self.limit}")
        self.count += 1
        for attempt in range(4):
            try:
                req = urllib.request.Request(self.base + path, headers={
                    "User-Agent": self.agent, "X-Requested-With": "XMLHttpRequest"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    body = r.read().decode("utf-8", "replace").lstrip("\ufeff")  # FIDE sends stray byte order marks
                time.sleep(self.delay)
                return body
            except urllib.error.HTTPError as e:
                if e.code in (401, 403, 429):
                    raise Blocked(f"FIDE answered {e.code} for {path}. Stop, and do not work around it.")
                if e.code == 404:
                    return ""
                err = e
            except OSError as e:
                err = e
            time.sleep(15 * (attempt + 1))
        raise RuntimeError(f"{path}: {err}")


def parse_list(body):
    """Return the event codes in a tournament list, given as JSON rows or as HTML links."""
    if not body.strip():
        raise RuntimeError("the tournament list came back empty: LIST_PATH needs fixing (HANDOFF.md, step 3)")
    try:
        data = json.loads(body)
    except ValueError:
        codes = re.findall(r"event=(\d+)", body)
        if not codes and "<table" not in body.lower():
            raise RuntimeError("the tournament list is in a format this parser does not know")
        return list(dict.fromkeys(codes))
    if isinstance(data, dict):
        # a federation with no events answers in an older shape: {"iTotalRecords": 0, "aaData": []}
        rows = data["data"] if "data" in data else data.get("aaData")
        if rows is None:
            raise RuntimeError(f"the tournament list has neither 'data' nor 'aaData': {body[:200]!r}")
    else:
        rows = data
    out = []
    for r in rows:
        first = r[0] if isinstance(r, list) else r.get("id") or r.get("event") or r.get("code")
        m = re.search(r"\d+", re.sub(r"<[^>]+>", "", str(first)))
        if not m:
            raise RuntimeError(f"no event code in list row {r!r}")
        out.append(m.group())
    return list(dict.fromkeys(out))


class Tables(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.row, self.cell = [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._end_row()
            self.row = []
        elif tag in ("td", "th"):
            self._end_cell()
            if self.row is None:
                self.row = []
            self.cell = ""

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self._end_cell()
        elif tag in ("tr", "table"):
            self._end_row()

    def handle_data(self, d):
        if self.cell is not None:
            self.cell += d

    def _end_cell(self):
        if self.cell is not None and self.row is not None:
            self.row.append(" ".join(self.cell.split()))
        self.cell = None

    def _end_row(self):
        self._end_cell()
        if self.row:
            self.rows.append(self.row)
        self.row = None


def parse_report(body):
    """Return {federation: [points, players]} for one event report."""
    t = Tables()
    t.feed(body)
    t.close()
    fed_i = chg_i = None
    out = {}
    for row in t.rows:
        names = [c.lower().rstrip(".") for c in row]
        if "fed" in names and "chg" in names:
            fed_i, chg_i = names.index("fed"), names.index("chg")
            continue
        if fed_i is None or len(row) <= chg_i or not re.fullmatch(r"[A-Z]{3}", row[fed_i]):
            continue
        try:
            chg = float(row[chg_i].replace("\u2212", "-").replace("+", ""))
        except ValueError:
            continue
        f = out.setdefault(row[fed_i], [0.0, 0])
        f[0] += chg
        f[1] += 1
    if fed_i is None:
        return None
    return {k: [round(v[0], 2), v[1]] for k, v in out.items()}


def is_info(code):
    """The information page names its own event code."""
    return lambda body: re.search(r"Event code\D{0,80}?\b%s\b" % code, re.sub(r"<[^>]+>|&nbsp;", " ", body)) is not None


def is_report(code):
    """The report page links to its own event."""
    return lambda body: re.search(r"event=%s\b" % code, body) is not None


def is_list(month):
    def ok(body):
        try:
            d = json.loads(body)
        except ValueError:
            return False
        if not isinstance(d, dict) or not ("data" in d or "aaData" in d):
            return False
        return all(str(r[7]).startswith(month) for r in d.get("data") or [])
    return ok


def parse_panel(body):
    """Return {month: number of events} for one federation, or None if unreadable."""
    try:
        return {r["frl_publish"][:7]: int(r["num1"]) for r in json.loads(body)}
    except (ValueError, KeyError, TypeError):
        return None


def time_control(body):
    """Read "Rated for December 2026 as Standard" from an event's information page."""
    m = re.search(r"\bRated for\b[^<>]{0,40}?\bas\s+(standard|rapid|blitz)\b", re.sub(r"\s+", " ", re.sub(r"<[^>]+>|&nbsp;", " ", body)), re.I)
    return m.group(1).lower() if m else "unknown"


def transfers(feds):
    """Yield (from, to, points): each event's losses shared among its gainers."""
    up = {f: v[0] for f, v in feds.items() if v[0] > 0}
    down = {f: -v[0] for f, v in feds.items() if v[0] < 0}
    if not up or not down:
        return
    su, sd = sum(up.values()), sum(down.values())
    moved = min(su, sd)
    for a, lost in down.items():
        for b, won in up.items():
            yield a, b, moved * lost / sd * won / su


def months(a, b):
    y, m = map(int, a.split("-"))
    while f"{y}-{m:02d}" <= b:
        yield f"{y}-{m:02d}"
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def read_lines(path):
    if not os.path.exists(path):
        return []
    out = []
    with open(path) as fh:
        for line in fh:
            try:
                out.append(json.loads(line))
            except ValueError:
                pass  # half-written last line after an interruption
    return out


def aggregate(events, lists, out_path, top):
    flows = collections.defaultdict(lambda: collections.defaultdict(float))
    places = collections.defaultdict(lambda: collections.defaultdict(lambda: [0.0, 0.0]))
    coverage = collections.defaultdict(lambda: {"events": 0, "hosts": 0})
    for r in lists:
        coverage[r["month"]]["hosts"] += 1
    for e in events:
        if e["tc"] in ("rapid", "blitz") or not e["feds"]:
            continue
        coverage[e["month"]]["events"] += 1
        for fed, (pts, _n) in e["feds"].items():
            places[fed][e["month"]][0 if fed == e["host"] else 1] += pts
        for a, b, p in transfers(e["feds"]):
            flows[e["month"]][(a, b)] += p
    net = {}
    for m, d in flows.items():
        pairs = {}
        for (a, b), p in d.items():
            key, sign = ((a, b), 1) if a < b else ((b, a), -1)
            pairs[key] = pairs.get(key, 0) + sign * p
        rows = [[a, b, round(p)] if p > 0 else [b, a, round(-p)] for (a, b), p in pairs.items() if abs(p) >= 1]
        net[m] = sorted(rows, key=lambda r: -r[2])[:top]
    data = {"method": "event-estimate", "coverage": coverage, "flows": net,
            "places": {f: {m: [round(v[0]), round(v[1])] for m, v in d.items()} for f, d in places.items()}}
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path + ".tmp", "w") as fh:
        json.dump(data, fh, separators=(",", ":"), sort_keys=True)
    os.replace(out_path + ".tmp", out_path)
    return data


def reconcile(data, holdings_path):
    """Compare event totals with the change measured from the monthly lists."""
    if not os.path.exists(holdings_path):
        return
    with open(holdings_path) as fh:
        h = json.load(fh)
    print("\nCheck against the monthly lists (points from games):")
    for m in sorted(data["coverage"]):
        if m not in h["months"][1:]:
            continue
        j = h["months"].index(m) - 1
        big = sorted(h["feds"], key=lambda f: -h["feds"][f]["active"][j + 1])[:8]
        print(" ", m, "  ".join(f"{f} {sum(data['places'].get(f, {}).get(m, [0, 0])):+d}/{h['feds'][f]['played'][j]:+d}" for f in big))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--from", dest="start", required=True)
    ap.add_argument("--to", dest="end", required=True)
    ap.add_argument("--countries", default="all", help="host federations, e.g. ESP,FRA (default: all)")
    ap.add_argument("--delay", type=float, default=2.0, help="seconds between requests")
    ap.add_argument("--max-requests", type=int, default=0)
    ap.add_argument("--top", type=int, default=400, help="largest pairs kept per month")
    ap.add_argument("--base-url", default=BASE)
    ap.add_argument("--cache", default=CACHE)
    ap.add_argument("--out", default="site/data/flows.json")
    ap.add_argument("--holdings", default="site/data/holdings.json")
    a = ap.parse_args()
    with open("site/data/federations.json") as fh:
        known = [c for c in json.load(fh) if c != "FID"]
    hosts = known if a.countries == "all" else a.countries.upper().split(",")
    os.makedirs(a.cache, exist_ok=True)
    ev_path, li_path = os.path.join(a.cache, "events.jsonl"), os.path.join(a.cache, "lists.jsonl")
    events, lists = read_lines(ev_path), read_lines(li_path)
    done = {e["event"] for e in events}
    listed = {(r["month"], r["host"]) for r in lists}
    client, stopped = Client(a.base_url, a.delay, a.max_requests), None
    panels, streak, incomplete = {}, 0, []
    try:
        with open(ev_path, "a") as ev, open(li_path, "a") as li:
            for month in months(a.start, a.end):
                for host in hosts:
                    if (month, host) in listed:
                        continue
                    if host not in panels:
                        panels[host] = parse_panel(client.get_checked(PANEL_PATH.format(country=host), lambda b: parse_panel(b) is not None))
                    want = panels[host].get(month, 0)
                    path = LIST_PATH.format(country=host, period=month + "-01")
                    codes = parse_list(client.get_checked(path, lambda b: is_list(month)(b) and len(parse_list(b)) == want))
                    missed = 0
                    for code in codes:
                        if code in done:
                            continue
                        try:
                            tc = time_control(client.get_checked(INFO_PATH.format(event=code), is_info(code)))
                            feds = None if tc in ("rapid", "blitz") else parse_report(client.get_checked(REPORT_PATH.format(event=code), is_report(code)))
                        except BadPage as e:
                            missed += 1
                            streak += 1
                            print(f"  could not get a correct page for {e}", flush=True)
                            if streak >= 3:
                                raise Blocked("three events in a row never came back correctly")
                            continue
                        streak = 0
                        rec = {"event": code, "month": month, "host": host, "tc": tc, "feds": feds}
                        ev.write(json.dumps(rec) + "\n")
                        ev.flush()
                        events.append(rec)
                        done.add(code)
                    if missed:
                        print(f"{month} {host}: {missed} of {len(codes)} events missing, run again to retry", flush=True)
                        incomplete.append(f"{month} {host}")
                        continue
                    row = {"month": month, "host": host, "events": len(codes)}  # written only once the host is complete
                    li.write(json.dumps(row) + "\n")
                    li.flush()
                    lists.append(row)
                    print(f"{month} {host}: {len(codes)} events ({client.count} requests so far)", flush=True)
    except Blocked as e:
        stopped = str(e)
    except BadPage as e:
        stopped = f"FIDE never returned a correct page for {e}"
    print(f"\n{client.count} requests, {client.bad} wrong or empty pages rejected")
    kinds = collections.Counter(e["tc"] for e in events)
    empty = sum(1 for e in events if e["feds"] is None and e["tc"] not in ("rapid", "blitz"))
    print(f"\n{len(events)} events cached, by time control {dict(kinds)}, {empty} standard events without a readable table")
    if kinds["unknown"]:
        print("WARNING: events of unknown time control are being counted as standard. Fix time_control() before publishing.")
    reconcile(aggregate(events, lists, a.out, a.top), a.holdings)
    if incomplete:
        print("INCOMPLETE:", ", ".join(incomplete))
    if stopped:
        print("STOPPED:", stopped)
        return 2
    return 3 if incomplete else 0


if __name__ == "__main__":
    sys.exit(main())
