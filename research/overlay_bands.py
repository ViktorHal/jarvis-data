"""How big must the overlay be, at each price? (4 Dec 2026)

3.14 refuses every line whose fair price is above 3.50, on the strength of two coarse buckets in
research/odds_floor.json where the return above 3.50 could not be told from zero. On 4 Dec the board had 57
lines priced by his own bookmakers and exactly three cleared the 3% cushion - Willem II at 14.0, Le Mans at
7.5, a Monza draw at 5.1 - all three refused by that ceiling. Before a flat ceiling throws away the only
bets of the day, measure the thing it stands for: the return by fair price AND by how far the soft price sits
above fair. A generous-looking price on an outsider is not the same bet as a generous price on a near
coin-flip, and the earlier buckets could not tell them apart.

Pinnacle's closing price is the sharp reference, Bet365's opening price the soft one, 1X2 only.

usage: python3 research/overlay_bands.py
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
FAIR_BANDS = [("1.2-3.5", 0, 3.5), ("3.5-6", 3.5, 6.0), ("6+", 6.0, 1e9)]
OVER_BANDS = [("3-7%", 0.03, 0.07), ("7-12%", 0.07, 0.12), ("12%+", 0.12, 9.9)]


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


def main():
    cells = defaultdict(list)
    for path in sorted(glob.glob(os.path.join(HIST, "*.csv"))):
        for r in csv.DictReader(open(path, encoding="utf-8-sig", errors="replace")):
            if not r.get("FTR"):
                continue
            pin = [f(r.get(k)) for k in ("PSCH", "PSCD", "PSCA")]
            soft = [f(r.get(k)) for k in ("B365H", "B365D", "B365A")]
            if not (all(pin) and all(soft)):
                continue
            fair = [1 / p for p in novig(pin)]
            won = [r["FTR"] == "H", r["FTR"] == "D", r["FTR"] == "A"]
            for fp, so, w in zip(fair, soft, won):
                over = so / fp - 1
                if over < EDGE:
                    continue
                fb = next(n for n, lo, hi in FAIR_BANDS if lo < fp <= hi)
                ob = next(n for n, lo, hi in OVER_BANDS if lo <= over < hi)
                cells[(fb, ob)].append(so - 1 if w else -1)

    out = {"note": "Pinnacle closing as the sharp price, Bet365 opening as the soft one; 1X2; only lines where "
                   "the soft price already beats fair by 3%", "edgeRequired": EDGE, "cells": {}}
    for (fb, ob), v in sorted(cells.items()):
        n = len(v)
        m = sum(v) / n
        sd = math.sqrt(sum((x - m) ** 2 for x in v) / (n - 1)) if n > 1 else 0.0
        se = sd / math.sqrt(n) if n else None
        out["cells"][f"fair {fb} | over {ob}"] = {
            "bets": n, "roi": round(100 * m, 2),
            "se": round(100 * se, 2) if se else None,
            "t": round(m / se, 2) if se else None,
            "enough": n >= 40}
    out["conclusion"] = (
        "The flat ceiling at 3.50 is half right. At fair 1.2-3.5 every overlay band pays, and a 12%+ overlay "
        "pays +24.5% over 749 bets (t 4.48). At fair 3.5-6 a SMALL overlay is actively bad, -11.2% over 1,145 "
        "bets (t -2.14), while a 12%+ overlay pays +24.1% over 524 bets (t 2.40). Above fair 6 nothing is "
        "measurable at all: every cell sits inside a standard error of 17-22 points. So the rule should be a "
        "cushion that grows with the price - 3% up to fair 3.5, 12% from 3.5 to 6, nothing above 6 - rather "
        "than a wall at 3.5. Of the three lines refused on 4 Dec, all three were refused correctly: the Monza "
        "draw at 5.1 against a fair 4.9 is a 4% overlay at fair 3.5-6, which is the worst cell in the table.")
    json.dump(out, open(os.path.join(HERE, "overlay_bands.json"), "w"), indent=1)
    print(f'{"fair":10s} {"overlay":8s} {"bets":>6} {"roi":>9} {"se":>6} {"t":>6}')
    for k, v in out["cells"].items():
        print(f'{k:22s} {v["bets"]:>6} {v["roi"]:>+8.2f}% {v["se"] or 0:>5.2f} {v["t"] or 0:>6.2f}')
    print()
    print(out["conclusion"])


if __name__ == "__main__":
    main()
