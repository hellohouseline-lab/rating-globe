"""Offline test of build_broadcast_flows.py on small made-up games. Run from the repo root."""
import collections, io, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipeline"))
import build_broadcast_flows as b
# FIDE table 8.1.2 and the 400-point rule
assert [b.expected(2000, x) for x in (2000, 1997, 1996, 1609, 1608)] == [.5, .5, .51, .91, .92]
assert b.expected(1500, 2300) == .08 and b.expected(2300, 1500) == .92 and b.expected(2700, 2000) == .99 and b.expected(1608, 2000) == .08
assert abs(40 * (1 - b.expected(1657, 1657 + 0)) - 20) < 1e-9 and b.expected(2700, 1900) == 1.0
for tc, m in {"90+30": 120, "5400+30": 120, "1800+3": 33, "180+2": 5, "600": 10, "1:30:30": 120, "40/6600:1800+30": 170, "90 min /40m + 30 min + 30 sec": 150,
              "90'+30''": 120, "90m+30s": 120, "15' + 10''": 25, "Standard: 60 minutes with 30 second increment from move 1": 90,
              "40 moves in 90 minutes, plus 30 minutes, plus 30 seconds per move from move 1": 150, "G: 20 minutes + 5 seconds incr. from move 1": 25}.items():
    assert b.minutes_for_60(tc) == m, (tc, b.minutes_for_60(tc))
assert b.minutes_for_60("") is None and b.minutes_for_60("unknown") is None
P = {1: ("IND", 1600, True, 40, 0), 2: ("ESP", 2000, True, 20, 0), 3: ("ESP", 2000, True, 20, 0), 4: ("FRA", 2000, True, 10, 0)}
def g(w, bl, res, tc="90+30", moves="1. e4 { [%clk 1:30:00] } 1... e5 2. Nf3 Nc6", name="Open", **kw):
    t = {"Event": name, "BroadcastName": name, "Result": res, "Variant": "Standard", "WhiteFideId": str(w), "BlackFideId": str(bl), "TimeControl": tc, **kw}
    return "".join(f'[{k} "{v}"]\n' for k, v in t.items() if v) + f"\n{moves} {res}\n\n"
pgn = (g(1, 2, "1-0") + g(1, 2, "1-0", moves="1. e4 e5 2. Nf3 Nc6 3. Bb5")                                   # the same game relayed twice counts once
       + g(2, 3, "1-0") + g(4, 2, "1/2-1/2")                             # one federation; a level draw moves nothing
       + g(4, 1, "1-0", tc="", moves="1. d4 { [%clk 1:30:30] } 1... d5 2. c4 e6")  # no time control: the clock says classical
       + g(1, 2, "1-0", tc="3+2", moves="1. e4 { [%clk 0:03:00] } 1... c5 2. Nf3 d6") + g(1, 2, "1-0", name="Club Rapid") + g(1, 2, "1-0", tc="90+30", moves="1. c4 { [%clk 0:03:00] } 1... e5 2. g3 d5")
       + g(1, 2, "*") + g(1, 2, "1-0", moves="") + g(4, 2, "1-0", moves="1. e4") + g(2, 1, "1-0", moves="1. f3 e5 2. g4 Qh4#") + g(1, 9, "1-0") + g(1, 0, "1-0") + g(1, 2, "1-0", Variant="Chess960") + g(1, 2, "1-0", WhiteTitle="BOT"))
r = b.collect(io.StringIO(pgn), P)
assert r["why"]["used"] == 4 and r["why"]["same game relayed twice"] == 1 and r["why"]["all games"] == 16, r["why"]
# junior gains 40 x .92 = 36.8, adult loses 20 x .92 = 18.4: only 18.4 passes across
assert {k: round(v, 2) for k, v in r["flows"].items()} == {("ESP", "IND"): 18.4, ("IND", "FRA"): .8}, r["flows"]
assert round(r["between"]["IND"], 2) == 33.6 and round(r["between"]["ESP"], 2) == -18.4
assert b.net(r["flows"]) == [["ESP", "IND", 18], ["IND", "FRA", 1]]
assert b.both_ways(collections.Counter({("ESP", "IND"): 18.2, ("IND", "ESP"): 5.6, ("FRA", "IND"): .3})) == [["ESP", "IND", 18, 6]]
assert r["why"]["forfeit or no moves"] == 2 and r["why"]["result contradicts checkmate"] == 1
# the next list: a wrong result is dropped, and an event FIDE has not rated is held back
after = lambda n, a, b_: {1: ("IND", 1600 + a, True, 40, n), 2: ("ESP", 2000 + b_, True, 20, n)}
one = g(1, 2, "1-0")
assert b.collect(io.StringIO(one), P, after(1, 37, -18))["why"]["used"] == 1
bad = b.collect(io.StringIO(one), P, after(1, -3, 2))["why"]
assert bad["result disagrees with FIDE for both players"] == 1 and not bad["used"], bad
assert b.collect(io.StringIO(one), P, after(0, 0, 0))["why"]["event not on FIDE's next list, held over"] == 1
# held over: rated on the list after next, with the ratings of the month it was played; dropped if still missing
first = b.collect(io.StringIO(one), P, after(0, 0, 0))
assert len(first["held"]) == 1 and not first["flows"]
P2 = {k: (v[0], v[1] + 100, *v[2:]) for k, v in P.items()}
later = b.collect(io.StringIO(""), P2, after(1, 137, 82), carried=first["held"])
assert later["why"]["used"] == 1 and later["flows"] == b.collect(io.StringIO(one), P, after(1, 37, -18))["flows"], later
# the rest of an event that began last month keeps last month's ratings
rest = b.collect(io.StringIO(g(1, 2, "1-0", moves="1. d4 { [%clk 1:30:00] } 1... d5 2. c4 e6")), P2, after(2, 174, 64), carried=first["held"], earlier=P)
assert rest["why"]["used"] == 2 and rest["flows"][("ESP", "IND")] == 2 * later["flows"][("ESP", "IND")], rest
gone = b.collect(io.StringIO(""), P2, after(0, 0, 0), carried=first["held"])
assert gone["why"]["held over before and still not rated"] == 1 and not gone["held"] and not gone["flows"]
assert b.collect(io.StringIO(one), P, after(1, 37, -18), carried=first["held"])["why"]["used"] == 1  # same game in both files
# an event FIDE rated in one piece on the list after next is held even if other games fill the next list
start = b.prepare(io.StringIO(g(1, 2, "1-0")), P); more = b.prepare(io.StringIO(g(1, 2, "1-0", moves="1. d4 { [%clk 1:30:00] } 1... d5 2. c4 e6")), P2)
start[1][0]["date"], more[1][0]["date"] = "2026-05-30", "2026-06-01"
rated = lambda n: {1: ("IND", 1600, True, 40, n), 2: ("ESP", 2000, True, 20, n)}
assert len(b.collect(start, P, rated(1), ahead=more[1], after2=rated(2))["held"]) == 1  # 1 then 2 games: the whole event is on the later list
assert not b.collect(start, P, rated(1), ahead=more[1], after2=rated(1))["held"]        # 1 then 1: rated in two parts
long = g(1, 2, "1-0", moves="1. e4 { [%clk 1:30:00] } 1... e5 2. Nf3 Nc6 3. Bb5 a6 4. Ba4 Nf6 5. O-O Be7 6. Re1 b5")
again = b.collect(io.StringIO(long), P, previous=b.collect(io.StringIO(long), P)["used"])["why"]
assert again["already counted last month"] == 1 and not again["used"]
assert not b.is_classical({"TimeControl": "50+5"}, "{ [%clk 0:50:00] }") and b.is_classical({"TimeControl": "60+0"}, "{ [%clk 1:00:00] }")
assert not b.same_game("e4 e5 Nf3 Nc6".split(), "e4 e5 Nf3 Nf6".split())
assert b.is_classical({"TimeControl": "15+10"}, "{ [%clk 1:30:00] }") and b.is_classical({"TimeControl": "90+30"}, "{ [%clk 0:00:30] } { [%clk 1:29:00] }")
# older 400-point rules: until February 2024 only the favourite was covered, for the largest gap in each tournament
O = {1: ("IND", 2500, True, 10, 0), 2: ("ESP", 2050, True, 20, 0), 3: ("ESP", 1900, True, 20, 0)}
two = lambda day: g(1, 2, "1-0", Date=day) + g(1, 3, "1-0", Date=day, moves="1. d4 { [%clk 1:30:00] } 1... d5 2. c4 e6")
def points(day):
    return {k: round(v[0], 1) for k, v in b.collect(io.StringIO(two(day)), O)["per"].items()}
assert points("2024.02.10") == {1: 1.4, 2: -1.2, 3: -0.4}, points("2024.02.10")
assert points("2024.03.10") == points("2025.11.10") == {1: 1.6, 2: -1.6, 3: -1.6}
T = {1: ("IND", 2700, True, 10, 0), 2: ("ESP", 2050, True, 20, 0), 3: ("ESP", 1900, True, 20, 0)}
top = lambda day: b.collect(io.StringIO(two(day)), T)["per"][1][0]
assert abs(top("2025.09.10") - 1.6) < 1e-9 and top("2025.10.10") < .2   # 2650 and over: covered until September 2025
# March 2024: FIDE raised ratings under 2000 after counting the games
up = b.check({1: [10.0, 1, 40]}, {1: ("IND", 1500, True, 40, 0)}, {1: ("IND", 1706, True, 40, 1)}, "2024-03")
assert abs(up[1]) < 1e-6
# the monthly job: what is missing, seen from a given day
import datetime
day = datetime.date.fromisoformat
assert b.missing({"2026-11": [], "2026-12": []}, day("2026-12-31")) is None
assert b.missing({"2026-11": [], "2026-12": []}, day("2027-01-02")) == ("2026-11", "2026-12")   # December again, then January
assert b.missing({"2026-12": []}, day("2027-03-06")) == ("2026-11", "2027-02")                   # catches up after a gap
assert b.missing({"2026-12": [], "2027-01": []}, day("2027-01-18")) is None and b.missing({}, day("2027-01-02")) is None
assert b.prev_month("2026-01") == "2025-12"
assert b.next_month("2026-12") == "2027-01" and b.next_month("2026-11") == "2026-12"
print("broadcast flows: ok (FIDE table, time controls, duplicates, filters, K gap, check)")
