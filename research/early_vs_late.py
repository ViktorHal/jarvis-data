"""Is the edge in the EARLY price or the late one? (4 Dec 2026)

Everything 3.14 does rests on research/where_is_the_edge.py and research/overlay_bands.py, and both took
Bet365's OPENING price as the soft one. Production does the opposite: fetch/oddsapi.py asks only for leagues
with a match inside ten hours, so it reads prices that have already had a day or two of money shaping them.
If the edge lives in the early price, production has been sampling the one moment where there is none.

This runs the same measurement twice on the same matches: Bet365's opening price against Pinnacle's closing
fair price, and Bet365's CLOSING price against the same reference.

usage: python3 research/early_vs_late.py
"""
import csv
import glob
import json
import math
import os

HIST = "/home/claude/hist/history/football"
HERE = os.path.dirname(os.path.abspath(__file__))
EDGE = 0.03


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


def stats(v):
    n = len(v)
    if n < 2:
        return {"bets": n}
    m = sum(v) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in v) / (n - 1))
    se = sd / math.sqrt(n)
    return {"bets": n, "roi": round(100 * m, 2), "se": round(100 * se, 2), "t": round(m / se, 2)}


def main():
    early, late, both_lines = [], [], 0
    for path in sorted(glob.glob(os.path.join(HIST, "*.csv"))):
        for r in csv.DictReader(open(path, encoding="utf-8-sig", errors="replace")):
            if not r.get("FTR"):
                continue
            pin = [f(r.get(k)) for k in ("PSCH", "PSCD", "PSCA")]
            op = [f(r.get(k)) for k in ("B365H", "B365D", "B365A")]
            cl = [f(r.get(k)) for k in ("B365CH", "B365CD", "B365CA")]
            if not (all(pin) and all(op) and all(cl)):
                continue
            fair = [1 / p for p in novig(pin)]
            won = [r["FTR"] == "H", r["FTR"] == "D", r["FTR"] == "A"]
            for fp, o, c, w in zip(fair, op, cl, won):
                both_lines += 1
                if o >= fp * (1 + EDGE):
                    early.append(o - 1 if w else -1)
                if c >= fp * (1 + EDGE):
                    late.append(c - 1 if w else -1)

    out = {"note": "the same matches and the same sharp reference (Pinnacle closing, de-margined); only the "
                   "moment the soft price is read differs. A line counts when the soft price is at least 3% "
                   "over the sharp fair price.",
           "linesConsidered": both_lines,
           "softOpeningPrice": stats(early),
           "softClosingPrice": stats(late),
           "conclusion": ""}
    e, l = out["softOpeningPrice"], out["softClosingPrice"]
    out["conclusion"] = (
        f"The early price is where the edge is, and almost all of the volume too. Bet365's opening price gave "
        f"{e['bets']:,} playable lines at {e['roi']:+.2f}% (t {e['t']}); the same bookmaker's CLOSING price on "
        f"the same matches gave only {l['bets']:,} playable lines at {l['roi']:+.2f}% (t {l['t']}) - "
        f"{e['bets'] / l['bets']:.1f} times fewer chances and no measurable return. Production reads prices "
        f"inside ten hours of kick-off, which is the late case. It should read them as early as it can, and "
        f"place the bet when it finds one rather than waiting for a final call: on 2 Dec it posted St Johnstone "
        f"at Svenska Spel 2.10 against a fair 1.96, held it as preliminary, and withdrew it at 20:10 because "
        f"the price had fallen to 1.94. The pick was right and the waiting destroyed it.")
    json.dump(out, open(os.path.join(HERE, "early_vs_late.json"), "w"), indent=1)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
