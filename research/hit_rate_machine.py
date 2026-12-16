"""Can a machine that simply picks winners make money? (16 Dec 2026)

The owner: "If I win every bet I place, I make money. I want to build a machine that gives me bets that come
in all the time, instead of one that beats the bookmakers."

It is a fair question and it deserves a measurement, not a lecture. So: take the same history, the same two
markets (1X2 and over/under 2.5) and the same soft bookmaker, and back EVERY line at a given price, with no
check on whether the price is generous. That is exactly the machine he describes - pick the likely thing,
take whatever is paid. Then compare it, band by band, with the machine that only fires when the soft price
already beats the sharp fair price by 3 % (research/odds_floor.json, Jarvis 3.14).

If the hit rate were the lever, the first machine would win and the second would be beside the point.

usage: python3 research/hit_rate_machine.py
"""
import csv
import glob
import json
import math
import os
from collections import defaultdict

HIST = "/home/claude/hist/history/football"
HERE = os.path.dirname(os.path.abspath(__file__))
EDGE = 0.03
BUCKETS = [(1.0, 1.2), (1.2, 1.3), (1.3, 1.4), (1.4, 1.5), (1.5, 1.7), (1.7, 2.0),
           (2.0, 2.5), (2.5, 3.5), (3.5, 5.0), (5.0, 99.0)]


def f(x):
    try:
        v = float(x)
        return v if v > 1 else None
    except (TypeError, ValueError):
        return None


def novig(ps):
    inv = [1 / p for p in ps]
    s = sum(inv)
    return [x / s for x in inv]


def lines():
    """Every line with both a sharp and a soft price: (soft price, fair price, won)."""
    for path in sorted(glob.glob(os.path.join(HIST, "*.csv"))):
        for r in csv.DictReader(open(path, encoding="utf-8-sig", errors="replace")):
            res = r.get("FTR")
            if not res:
                continue
            sharp = [f(r.get(k)) for k in ("PSCH", "PSCD", "PSCA")]
            soft = [f(r.get(k)) for k in ("B365H", "B365D", "B365A")]
            if all(sharp) and all(soft):
                fair = [1 / p for p in novig(sharp)]
                for i, out in enumerate("HDA"):
                    yield soft[i], fair[i], res == out
            sh = [f(r.get(k)) for k in ("PC>2.5", "PC<2.5")]
            so = [f(r.get(k)) for k in ("B365>2.5", "B365<2.5")]
            try:
                tot = int(r["FTHG"]) + int(r["FTAG"])
            except (KeyError, TypeError, ValueError):
                continue
            if all(sh) and all(so):
                fair = [1 / p for p in novig(sh)]
                for i, won in enumerate((tot > 2.5, tot < 2.5)):
                    yield so[i], fair[i], won


def tally(rows):
    by = defaultdict(lambda: {"n": 0, "won": 0, "stake": 0.0, "ret": 0.0})
    for price, fair, won in rows:
        for lo, hi in BUCKETS:
            if lo <= price < hi:
                d = by[(lo, hi)]
                d["n"] += 1
                d["won"] += won
                d["stake"] += 1
                d["ret"] += price if won else 0.0
                break
    out, tot = {}, {"n": 0, "won": 0, "ret": 0.0, "stake": 0.0}
    for (lo, hi), d in sorted(by.items()):
        p = d["won"] / d["n"] if d["n"] else 0
        mean_price = d["ret"] / d["won"] if d["won"] else 0
        se = 100 * math.sqrt(p * (1 - p) * mean_price ** 2 / d["n"]) if d["n"] else None
        out[f"{lo}-{hi}"] = {
            "bets": d["n"],
            "hitRate": round(100 * p, 1) if d["n"] else None,
            "roi": round(100 * (d["ret"] - d["stake"]) / d["stake"], 2) if d["stake"] else None,
            "roiSE": round(se, 2) if se is not None else None}
        for k in ("n", "won", "ret", "stake"):
            tot[k] += d[k]
    all_ = {"bets": tot["n"],
            "hitRate": round(100 * tot["won"] / tot["n"], 1) if tot["n"] else None,
            "roi": round(100 * (tot["ret"] - tot["stake"]) / tot["stake"], 2) if tot["stake"] else None}
    return out, all_


def main():
    rows = list(lines())
    every, every_all = tally(rows)
    picky, picky_all = tally([r for r in rows if r[0] >= r[1] * (1 + EDGE)])
    cmp_ = {}
    for k in every:
        e, p = every[k], picky.get(k) or {}
        cmp_[k] = {"everyBet": {"bets": e["bets"], "hitRate": e["hitRate"], "roi": e["roi"]},
                   "onlyWhenGenerous": {"bets": p.get("bets"), "hitRate": p.get("hitRate"),
                                        "roi": p.get("roi")},
                   "hitRateDiff": (round(p["hitRate"] - e["hitRate"], 1)
                                   if p.get("hitRate") is not None and e["hitRate"] is not None else None),
                   "roiDiff": (round(p["roi"] - e["roi"], 2)
                               if p.get("roi") is not None and e["roi"] is not None else None)}
    out = {"note": "Pinnacle closing as the sharp price, Bet365 closing as the soft one; 1X2 and over/under "
                   "2.5. everyBet backs every line at that price with no check on the price; "
                   "onlyWhenGenerous backs it only when the soft price already beats the sharp fair price "
                   "by 3 %. Flat stakes, whole history.",
           "edgeRequired": EDGE,
           "everyBet": every_all, "onlyWhenGenerous": picky_all, "byPrice": cmp_}
    json.dump(out, open(os.path.join(HERE, "hit_rate_machine.json"), "w"), indent=1)
    print(json.dumps({"everyBet": every_all, "onlyWhenGenerous": picky_all}, indent=1))
    for k, v in out["byPrice"].items():
        print(k, v["everyBet"], "->", v["onlyWhenGenerous"])


if __name__ == "__main__":
    main()
