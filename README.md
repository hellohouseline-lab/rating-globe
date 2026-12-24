# Rating globe

Which countries take FIDE rating points from which in over-the-board classical chess, and how it has moved since December 2023. No online games: Lichess is only the source of live relays from in-person tournaments.

**Live site:** https://hellohouseline-lab.github.io/rating-globe/

A static site (`site/`) plus one script (`pipeline/build_holdings.py`) that turns FIDE's monthly standard rating lists into federation totals. A GitHub Action runs the script each month, saves the result to `site/data/holdings.json` and publishes the site to GitHub Pages. The same job adds the new month of arcs once Lichess has published its games.

## How it works

1. On the 2nd, 6th, 12th and 18th of each month the action downloads any monthly list it has not seen yet from `ratings.fide.com/download/`.
2. Each list is totalled by federation: rated players, active players, their rating points, points above the 1400 floor, top rating, players on K=40.
3. Each list is compared with the month before, and every federation's change in points is split into games played, new players, players returning, players going inactive, federation transfers and the March 2024 adjustment. The script stops if the parts do not add up to the change.
4. Only federation totals are saved. No player rows are stored.

## Run it yourself

    python pipeline/build_holdings.py --out site/data
    python -m http.server --directory site 8000

The first run downloads 37 lists (about 480 MB in total, a few seconds apart) and takes roughly ten minutes. Later runs fetch only the new month and the one before it.

`tests/make_fixture.py` writes small made-up lists in FIDE's file layout for testing offline:

    python tests/make_fixture.py /tmp/fx/download
    python -m http.server --directory /tmp/fx 8799 &
    python pipeline/build_holdings.py --out /tmp/out --base-url http://localhost:8799/download --end 2024-05 --pause 0

## Arcs

The arcs come from over-the-board games relayed on Lichess. `pipeline/build_broadcast_flows.py` downloads one month of relayed games and the FIDE lists either side of it, works out each player's rating change, and adds the month to `site/data/flows.json`. It needs Python 3.14 or newer.

    python3 pipeline/build_broadcast_flows.py --month 2026-11
    python3 tests/test_broadcast_flows.py

The site has the 36 lists from January 2024 to December 2026 (games from December 2023 to November 2026). Coverage is about 1% to 5% of FIDE rated games up to April 2024, because few relayed games carried player IDs then, and 7% to 18% since. It leans towards stronger events. Each run also redoes the month before, because FIDE rates some events a month late. To build several months: `--from 2023-12 --month 2026-11 --min-games 500` (January 2024 has only 858 usable games). Relayed games are CC BY-SA 4.0 from database.lichess.org, so `site/data/flows.json` is shared under CC BY-SA 4.0 too. There are no keys or passwords in this project.

The page opens on **Gains and losses** with the latest **12 months** added up; **3 years** adds up everything (both are summed in the browser from the monthly data); **Month by month** brings back the slider and Play. It shows **All countries** and **Net only**, with a ranking of countries by net points; the small flows are hidden until you lower the limit under the map. That limit is on the net flow between two countries (what is left after points each way cancel out), not on all the points that changed hands. **Both ways** draws one line per direction; **Net only** draws the difference. **Flat map** shows the whole world without a hidden side. Zoom with the buttons, a pinch, a double click or the + and - keys.

## How it is measured

- **The source is FIDE's own list.** FIDE publishes every standard rating once a month. The list is added up by federation and only the totals are kept.
- **Only active players count** towards holdings: those with a rated game in the last year, under the flag they are registered with.
- **Won or lost at the board** is the new rating minus the old one for every player active under the same flag two months running. FIDE also corrects ratings of players who had no games, mostly by a point or two, and on some lists that touches about 50,000 players. Those corrections are included.
- **The world total is not zero.** Each player's change is their own K-factor times how far they beat expectation, so a junior on K=40 gains more than an adult on K=20 loses to them.
- **March 2024 is separate.** FIDE raised every standard rating under 2000 by 0.40 x (2000 - rating). That is never counted as won at the board.
- **Flows cover relayed games only.** For each classical game between two rated players both changes are worked out from FIDE's rules at the time, and the smaller of the two passes from one country to the other. The extra from a K-factor gap is left out. An event is counted on the first of the next two lists that appears to include it, or not at all.
- **Do not compare the size of one year with another:** coverage grew. Relayed results contain some errors, so small flows are approximate.
- Players under the FIDE flag have no place on the map, but their games count in the country totals.

### Older route, paused


`pipeline/crawl_flows.py` reads FIDE's tournament pages, up to two requests per event (the information page for the time control, then the report if it was standard), and writes `site/data/flows.json`. The globe draws arcs as soon as that file exists. Home and abroad totals are exact sums. The arcs are estimates: inside each event, points lost are shared among the federations that gained. Only federation totals per event are cached. Test it with `python tests/test_flows.py`.

## Credit

Ratings data © FIDE, from the monthly standard rating lists at ratings.fide.com. Map outlines from Natural Earth via world-atlas. Federation coordinates and names are in `site/data/federations.json`. Flags from [flag-icons](https://github.com/lipis/flag-icons) (MIT licence, in `site/flags/`).
