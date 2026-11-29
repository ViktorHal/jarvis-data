"""Is there a floor below which a verified price is still not worth taking? (30 Nov 2026)

The owner's question, after six correct picks that all sat at 1.21-1.34: "isn't it all the same what the odds
were? I win money on all six. Why is there a limit on which odds I may play?"

decision.py 3.14 answers it with a floor of 1.50, which was taken from the share of lines that are ever
playable - not from what the playable ones RETURNED. That is the wrong basis now that the price check costs
him nothing, so this measures the thing itself: among lines where the soft bookmaker already pays at least 3%
over the sharp fair price - the only lines Jarvis now offers at all - what did flat stakes return, by the
price actually on offer?

Pinnacle's closing price is the sharp reference, Bet365's the soft one, football-data's whole history.

usage: python3 research/odds_floor.py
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


def bets():
    """Every line where the soft price beat the sharp fair price by EDGE: (soft price, fair price, won)."""
    for path in sorted(glob.glob(os.path.join(HIST, "*.csv"))):
        for r in csv.DictReader(open(path, encoding="utf-8-sig", errors="replace")):
            res = r.get("FTR")
            if not res:
                continue
            # The same columns as research/where_is_the_edge.py: Bet365's OPENING price is the one he can
            # take, Pinnacle's CLOSING price is the market's final word on what it was worth.
            sharp = [f(r.get(k)) for k in ("PSCH", "PSCD", "PSCA")]
            soft = [f(r.get(k)) for k in ("B365H", "B365D", "B365A")]
            if all(sharp) and all(soft):
                fair = [1 / p for p in novig(sharp)]
                for i, out in enumerate("HDA"):
                    if soft[i] >= fair[i] * (1 + EDGE):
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
                    if so[i] >= fair[i] * (1 + EDGE):
                        yield so[i], fair[i], won


def main():
    by = defaultdict(lambda: {"n": 0, "won": 0, "stake": 0.0, "ret": 0.0, "clv": 0.0, "over": 0.0})
    for price, fair, won in bets():
        for lo, hi in BUCKETS:
            if lo <= price < hi:
                d = by[(lo, hi)]
                d["n"] += 1
                d["won"] += won
                d["stake"] += 1
                d["ret"] += price if won else 0.0
                d["clv"] += price / fair - 1          # value against the sharp closing price
                d["over"] += price / fair - 1
                break
    out = {"note": "Pinnacle closing as the sharp price, Bet365 closing as the soft one; 1X2 and over/under 2.5; "
                   "only lines where the soft price already beat the sharp fair price by 3% - the lines Jarvis 3.14 offers",
           "edgeRequired": EDGE, "byPrice": {}}
    tot = {"n": 0, "ret": 0.0, "stake": 0.0}
    for (lo, hi), d in sorted(by.items()):
        roi = 100 * (d["ret"] - d["stake"]) / d["stake"] if d["stake"] else None
        out["byPrice"][f"{lo}-{hi}"] = {
            "bets": d["n"], "hitRate": round(100 * d["won"] / d["n"], 1) if d["n"] else None,
            "roi": round(roi, 2) if roi is not None else None,
            "meanOverfair": round(100 * d["over"] / d["n"], 2) if d["n"] else None}
        tot["n"] += d["n"]
        tot["ret"] += d["ret"]
        tot["stake"] += d["stake"]
    # standard error of the ROI per bucket, so a small bucket cannot be read as a finding
    for (lo, hi), d in sorted(by.items()):
        key = f"{lo}-{hi}"
        p = d["won"] / d["n"] if d["n"] else 0
        mean_price = d["ret"] / d["won"] if d["won"] else 0
        var = p * (1 - p) * (mean_price ** 2)
        out["byPrice"][key]["roiSE"] = round(100 * math.sqrt(var / d["n"]), 2) if d["n"] else None
    out["all"] = {"bets": tot["n"], "roi": round(100 * (tot["ret"] - tot["stake"]) / tot["stake"], 2)}
    json.dump(out, open(os.path.join(HERE, "odds_floor.json"), "w"), indent=1)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
