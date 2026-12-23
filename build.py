"""Buy / Sell Pressure, built every hour from completed clock hours only.

Buy = tick volume of 1-minute bars that closed above the previous close, sell = below, flat = unchanged.
Every hour's totals are kept in history/YYYY-MM.csv. The feed itself only goes back about nine days, so
those files are the only long record: never delete or rewrite them. Each run refills any gap from the feed.
"""
import csv, json, os, re, statistics as st, subprocess, sys, time, urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
H = Path(__file__).parent; HIST = H / "history"; HIST.mkdir(exist_ok=True)
FX = "EURUSD GBPUSD AUDUSD NZDUSD USDJPY USDCHF USDCAD EURGBP EURJPY EURCHF EURCAD EURAUD EURNZD GBPJPY GBPCHF GBPCAD GBPAUD GBPNZD AUDJPY AUDCHF AUDCAD AUDNZD NZDJPY NZDCHF NZDCAD CADJPY CADCHF CHFJPY".split()
IDX = {"SPX500": "SPX500USD", "NAS100": "NAS100USD", "US30": "US30USD", "GER40": "DE30EUR", "JP225": "JP225USD", "HK50": "HK33HKD"}
MET = ["XAUUSD", "XAGUSD"]
ALL = FX + list(IDX) + MET
HOUR, MIN_MINUTES, KEEP_DAYS = 3600, 36, 90      # a usable hour has 36+ minutes of prices; normal = last 90 days

# ---- saved hours: {symbol: {hour end: (buy, sell, flat, minutes, close)}}
hours = defaultdict(dict)
files = sorted(HIST.glob("20*.csv"))
for f in files:
    with f.open(newline="") as fh:
        for r in csv.DictReader(fh):
            hours[r["symbol"]][int(r["hour_end"])] = (int(r["buy"]), int(r["sell"]), int(r["flat"]), int(r["minutes"]), float(r["close"]))
newest = min((max(hours[s]) if hours[s] else 0) for s in ALL)

# ---- fetch: enough 1-minute bars to cover the gap since the last saved hour
need = 20000 if not newest else int(min(20000, max(3000, (time.time() - newest) / 60 + 1500)))
raw = H / "bars_1m.json"
if "--no-fetch" not in sys.argv:
    raw.unlink(missing_ok=True)
    subprocess.run([os.environ.get("NODE_EXE", "node"), str(H / "fetch_1m.mjs"), str(raw), f"1:{need}", *["OANDA:" + IDX.get(s, s) for s in ALL]], check=True)
bars = json.loads(raw.read_text())["1"]
missing = [s for s in ALL if "OANDA:" + IDX.get(s, s) not in bars]
if missing: sys.exit(f"FATAL: no bars for {missing}")
now = (max(b[-1][0] for b in bars.values()) + 60) // HOUR * HOUR   # end of the last completed hour
touched = set()
for s in ALL:
    x = bars["OANDA:" + IDX.get(s, s)]
    first = x[0][0] // HOUR * HOUR + HOUR       # the first hour in the feed is partial
    agg = {}
    for (_, (_, p, _)), (t, (_, c, v)) in zip(x, x[1:]):
        e = t // HOUR * HOUR + HOUR
        if e <= first or e > now: continue
        a = agg.setdefault(e, [0, 0, 0, 0, 0.0])
        a[0 if c > p else 1 if c < p else 2] += int(v); a[3] += 1; a[4] = float(c)
    for e, a in agg.items():
        old = hours[s].get(e)
        if old is None or a[3] > old[3]:
            hours[s][e] = tuple(a); touched.add(time.strftime("%Y-%m", time.gmtime(e - 1)))
for m in touched:
    rows = sorted((e, ALL.index(s), s, *v) for s in ALL for e, v in hours[s].items() if time.strftime("%Y-%m", time.gmtime(e - 1)) == m)
    with (HIST / f"{m}.csv").open("w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n"); w.writerow("hour_end symbol buy sell flat minutes close".split())
        w.writerows((r[0], r[2], *r[3:]) for r in rows)

# ---- retail long share, from the public FX sentiment page (once a day); the last saved one if that fails
rf = HIST / "retail.csv"
saved = list(csv.DictReader(rf.open(newline=""))) if rf.exists() else []
try:
    page = urllib.request.urlopen("https://pridil.github.io/fx-sentiment-dashboard/", timeout=30).read().decode()
    d = json.loads(re.search(r'<script[^>]*id="payload"[^>]*>(.*?)</script>', page, re.S)[1])
    got = {s: d["pairs"][s]["lead"][-1] for s in FX + MET if d["pairs"].get(s, {}).get("lead")}
    got = {s: v for s, v in got.items() if v is not None}
    if d["lead"] != "MyFxBook" or len(got) < 20: raise ValueError(f"only {len(got)} pairs from {d['lead']}")
    if not any(r["captured_utc"] == d["captured_utc"] for r in saved):
        saved += [dict(captured_utc=d["captured_utc"], symbol=s, long_pct=str(v)) for s, v in got.items()]
        with rf.open("w", newline="") as fh:
            w = csv.DictWriter(fh, ["captured_utc", "symbol", "long_pct"], lineterminator="\n"); w.writeheader(); w.writerows(saved)
except Exception as ex:
    print("WARNING: retail data not refreshed:", ex)
rtime = max((r["captured_utc"] for r in saved), default=None)
retail = {r["symbol"]: float(r["long_pct"]) for r in saved if r["captured_utc"] == rtime}

# ---- the page's numbers
ny = datetime.fromtimestamp(now, ZoneInfo("America/New_York"))
d0 = ny.replace(hour=17, minute=0, second=0, microsecond=0)      # the FX day starts 17:00 New York
if d0 >= ny: d0 -= timedelta(days=1)
day = int(d0.timestamp()); K = (now - day) // HOUR
rows = []
for s in ALL:
    h = hours[s]; ends = sorted(e for e in h if now - KEEP_DAYS * 86400 <= e <= now)
    def win(e, k):
        v = [h[q] for q in range(e - (k - 1) * HOUR, e + 1, HOUR) if q in h]
        if sum(a[3] >= MIN_MINUTES for a in v) < max(1, .6 * k): return None
        u, d, f = (sum(a[i] for a in v) for i in range(3))
        return (u, d, f) if u + d else None
    closes = {}; last = None; have = sorted(h)
    def close(e):
        for q in range(e, e - 120 * HOUR, -HOUR):
            if q in h: return h[q][4]
    tf = []
    # "Today" for a market that opens later than FX = the hours it has actually traded since the FX day began
    traded = sum(1 for q in range(day + HOUR, now + 1, HOUR) if q in h)
    for i, back in enumerate((1, 4, K)):
        k = max(1, traded) if i == 2 else back
        a = win(now, k); base = close(now - back * HOUR)
        if not a or now not in h or not base: tf.append(None); continue
        u, d, f = a; tot = u + d + f; cur = u / (u + d); past, moves = [], []
        for e in ends:
            if e > now - k * HOUR: continue
            b, c0 = win(e, k), close(e - k * HOUR)
            if b and c0: past.append(b[0] / (b[0] + b[1])); moves.append((h[e][4] / c0 - 1) * 100)
        ok = len(past) >= 40; mv = (close(now) / base - 1) * 100; net = 100 * (u - d) / tot
        tf.append(dict(b=round(100*u/tot), s=round(100*d/tot), pc=round(100*sum(q < cur for q in past)/len(past), 1) if ok else None,
                       mv=round(mv, 3), z=round(100*(u-d)/(u+d), 2),
                       ag=ok and abs(net) >= 5 and abs(mv) >= .25 * st.pstdev(moves) and (mv > 0) != (net > 0)))
    hrs = [[e, h[e][4], round(100*h[e][0]/sum(h[e][:3])), round(100*h[e][1]/sum(h[e][:3]))] for e in ends if h[e][3] >= MIN_MINUTES and sum(h[e][:3])][-72:]
    rows.append(dict(n=s, g="Majors" if s in FX[:7] else "Crosses" if s in FX else "Indices" if s in IDX else "Metals",
                     dp=(3 if s.endswith("JPY") else 5) if s in FX else 1 if s in IDX else 2 if s == "XAUUSD" else 3,
                     p=close(now), tf=tf, h=hrs, r=round(retail[s]) if s in retail else None))
if sum(r["tf"][1] is not None for r in rows[:28]) < 28: print("WARNING: some FX pairs have no 4H reading")
cur = {}
for c in "USD EUR GBP JPY CHF CAD AUD NZD".split():
    cur[c] = []
    for i in range(3):
        q = [(1 if r["n"][:3] == c else -1) * r["tf"][i]["z"] for r in rows[:28] if c in (r["n"][:3], r["n"][3:]) and r["tf"][i]]
        cur[c].append(round(st.mean(q)) if q else 0)
start = max(min(hours[s]) for s in ALL)
out = dict(now=now, day=day, days=min(KEEP_DAYS, round((now - start) / 86400)), retail=rtime, rows=rows, cur=cur)
(H / "index.html").write_text((H / "template.html").read_text(encoding="utf8").replace("/*DATA*/null", json.dumps(out, separators=(",", ":"))), encoding="utf8")
(H / "stamp.txt").write_text(str(now))
print("built", datetime.fromtimestamp(now, timezone.utc), "asked for", need, "bars; saved hours", sum(map(len, hours.values())), "days", out["days"], "retail", rtime)
