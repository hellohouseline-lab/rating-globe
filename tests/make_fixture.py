"""Writes small made-up rating lists in FIDE's file layout so the pipeline can be tested offline."""
import os, random, sys, zipfile
out = sys.argv[1]; os.makedirs(out, exist_ok=True)
rnd = random.Random(7)
FEDS = ["IND", "ESP", "FRA", "GER", "ENG", "USA", "KAZ", "UZB", "JCI", "NOR", "CHN", "ITA"]
MON = ["jan","feb","mar","apr","may","jun","jul","aug","sep","oct","nov","dec"]
players = {}
def new(pid):
    return dict(fed=rnd.choice(FEDS), r=rnd.randint(1000, 2600), flag=rnd.choice(["", "", "", "i", "w", "wi"]), k=rnd.choice([40, 20, 20, 10]), g=0)
for i in range(1, 4001): players[i] = new(i)
truth = {}
def step(month):
    nxt = max(players) + 1
    one = 0
    for pid in list(players):
        p = players[pid]
        if rnd.random() < 0.01: del players[pid]; continue
        if rnd.random() < 0.01: p["fed"] = rnd.choice(FEDS)
        if rnd.random() < 0.05: p["flag"] = "" if "i" in p["flag"] else "i"
        p["g"] = 0
        if "i" not in p["flag"] and rnd.random() < 0.4:
            p["g"] = rnd.randint(1, 9); p["r"] = max(1000 if month <= "2024-03" else 1400, p["r"] + rnd.randint(-30, 34))
        if month == "2024-03" and p["r"] < 2000:
            p["r"] = round(p["r"] + 0.4 * (2000 - p["r"]))
    for j in range(60): players[nxt + j] = new(nxt + j)
def write(month, kinds):
    y, m = month.split("-"); stem = f"standard_{MON[int(m)-1]}{y[2:]}frl"
    if "xml" in kinds:
        x = ["<playerslist>"]
        for pid, p in players.items():
            x.append(f"<player><fideid>{pid}</fideid><name>Player, {pid}</name><country>{p['fed']}</country><sex>M</sex><title></title><w_title></w_title><o_title></o_title><foa_title></foa_title><rating>{p['r']}</rating><games>{p['g']}</games><k>{p['k']}</k><birthday>1990</birthday><flag>{p['flag']}</flag></player>")
        x.append("</playerslist>")
        with zipfile.ZipFile(f"{out}/{stem}_xml.zip", "w", zipfile.ZIP_DEFLATED) as z: z.writestr(f"{stem}.xml", "\n".join(x))
    if "txt" in kinds:
        head = f"{'ID Number':<15}{'Name':<61}{'Fed':<4}{'Sex':<4}{'Tit':<5}{'WTit':<5}{'OTit':<15}{'FOA':<4}{(MON[int(m)-1]+y[2:]).upper():<6}{'Gms':<4}{'K':<3}{'B-day':<6}{'Flag'}"
        rows = [head] + [f"{pid:<15}{('Player, '+str(pid)):<61}{p['fed']:<4}{'M':<4}{'':<5}{'':<5}{'':<15}{'':<4}{p['r']:<6}{p['g']:<4}{p['k']:<3}{1990:<6}{p['flag']}" for pid, p in players.items()]
        with zipfile.ZipFile(f"{out}/{stem}.zip", "w", zipfile.ZIP_DEFLATED) as z: z.writestr(f"{stem}.txt", "\n".join(rows))
months = ["2023-12", "2024-01", "2024-02", "2024-03", "2024-04", "2024-05"]
for i, mth in enumerate(months):
    if i: step(mth)
    write(mth, ["txt"] if mth == "2024-02" else ["xml", "txt"] if mth == "2024-04" else ["xml"])
print("fixture months", months)
