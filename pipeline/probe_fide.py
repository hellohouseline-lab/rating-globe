#!/usr/bin/env python3
"""Save a handful of FIDE tournament and game-calculation pages for inspection.

Ten requests, a few seconds apart. Nothing is parsed here: the point is to see
what FIDE's pages actually return before writing the flow crawler.
"""
import json
import os
import sys
import time
import urllib.request

country, period, player = sys.argv[1], sys.argv[2], sys.argv[3]
BASE = "https://ratings.fide.com"
PAGES = {
    "tournaments_page.html": f"{BASE}/rated_tournaments.phtml?country={country}&period={period}",
    "tournaments_data.txt": f"{BASE}/a_tournaments.php?country={country}&period={period}",
    "calculations_page.html": f"{BASE}/calculations.phtml?id_number={player}&period={period}&rating=0",
    "calculations_data.txt": f"{BASE}/a_indv_calculations.php?id_number={player}&rating_period={period}&t=0",
    "profile_page.html": f"{BASE}/profile/{player}/calculations",
    "robots.txt": f"{BASE}/robots.txt",
    "tournaments_panel.txt": f"{BASE}/a_tournaments_panel.php?country={country}&period={period}",
    "report.html": f"{BASE}/report.phtml?event=451269",
    "event_info.html": f"{BASE}/tournament_information.phtml?event=451269",
    "download_page.html": f"{BASE}/download_lists.phtml",
}
os.makedirs("probe", exist_ok=True)
report = {}
for name, url in PAGES.items():
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "rating-globe/1.0 (federation totals; one-off format check)", "X-Requested-With": "XMLHttpRequest"})
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read()
            report[name] = {"url": url, "status": r.status, "bytes": len(body), "type": r.headers.get("Content-Type")}
        with open(os.path.join("probe", name), "wb") as fh:
            fh.write(body)
    except Exception as e:
        report[name] = {"url": url, "error": str(e)}
    time.sleep(4)
with open("probe/report.json", "w") as fh:
    json.dump(report, fh, indent=2)
print(json.dumps(report, indent=2))
