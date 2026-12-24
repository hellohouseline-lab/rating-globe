"""Offline test of crawl_flows.py against pages shaped like FIDE's. Run from the repo root."""
import http.server, json, os, subprocess, sys, tempfile, threading
HEAD = "<tr><th>ID</th><th>Name</th><th>Fed</th><th>Tit.</th><th>Rc</th><th>Rp</th><th>W</th><th>N</th><th>Chg.</th></tr>"
def info(tc, code):
    return f"<table><tr><td>Event code</td><td width=500>&nbsp;{code}</a></td></tr><tr><td>Rated for</td><td>&nbsp;January 2024 as <b>{tc}</b></td></tr></table>"
def report(rows, code):
    r = "".join(f"<tr><td>{i}</td><td><a href='#'>P, {i}</a></td><td>{f}</td><td></td><td>1900</td><td></td><td>5</td><td>9</td><td>{c}</td></tr>" for i, (f, c) in enumerate(rows))
    return f"<a href=/tournament_information.phtml?event={code}>details</a><table>{HEAD}{r}<tr><td colspan=9>Rc average rating</td></tr></table>"
EVENTS = {"1": report([("IND", "60.0"), ("IND", "20"), ("ESP", "-30"), ("FRA", "-10")], "1"),
          "2": report([("IND", "-50"), ("IND", "10")], "2")}  # no report for 3: a blitz report must never be fetched
TC = {"1": "Standard", "2": "Standard", "3": "Blitz"}
LISTS = {"ESP": ["1", "3"], "IND": ["2"], "FRA": []}
hits, wrong = [], []
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        hits.append(self.path)
        first = self.path not in wrong
        if "event=2" in self.path and first:  # FIDE sometimes serves another event's page, or an empty shell
            wrong.append(self.path); body = EVENTS["1"] if "report" in self.path else info("Blitz", "1")
        elif "report" in self.path: body = EVENTS[self.path.split("event=")[1]]
        elif "information" in self.path: body = info(TC[self.path.split("event=")[1]], self.path.split("event=")[1])
        elif "panel" in self.path: body = json.dumps([{"num1": str(len(LISTS[self.path.split("country=")[1][:3]])), "frl_publish": "2024-01-01", "txt2": "January 2024"}])
        elif first and "country=ESP" in self.path: wrong.append(self.path); body = ""
        else:
            codes = LISTS[self.path.split("country=")[1][:3]]
            body = "\ufeff" + json.dumps({"data": [[c, f"<a href=/report.phtml?event={c}>Open</a>", "City", "s", "", "", "January 2024", "2024-01-01", "1"] for c in codes]} if codes else {"iTotalRecords": 0, "aaData": []})
        self.send_response(200); self.end_headers(); self.wfile.write(body.encode())
    def log_message(self, *a): pass
srv = http.server.HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
d = tempfile.mkdtemp()
cmd = [sys.executable, "pipeline/crawl_flows.py", "--from", "2024-01", "--to", "2024-01", "--countries", "ESP,IND,FRA", "--delay", "0",
       "--base-url", f"http://127.0.0.1:{srv.server_port}", "--cache", d, "--out", d + "/o/flows.json", "--holdings", "none"]
env = dict(os.environ, no_proxy="127.0.0.1")
assert subprocess.run(cmd + ["--max-requests", "5"], env=env, stdout=subprocess.DEVNULL).returncode == 2
subprocess.run(cmd, check=True, env=env, stdout=subprocess.DEVNULL)
assert sum("report" in h for h in hits) == 3 and sum("information" in h for h in hits) == 4, "an event was fetched twice, a wrong page was accepted, or a blitz report was read"
r = json.load(open(d + "/o/flows.json"))
assert r["flows"]["2024-01"] == [["ESP", "IND", 30], ["FRA", "IND", 10]], r["flows"]
assert r["places"]["IND"]["2024-01"] == [-40, 80], r["places"]
assert r["places"]["ESP"]["2024-01"] == [-30, 0] and r["coverage"]["2024-01"] == {"events": 2, "hosts": 3}
n = len(hits); subprocess.run(cmd, check=True, env=env, stdout=subprocess.DEVNULL); assert len(hits) == n, "a finished crawl made requests"
print("flows: ok (resume, blitz excluded, wrong pages rejected, transfers, home and away)")
