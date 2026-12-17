"""What would the 3.18 rule have paid over the last two seasons, at 40 kr a bet? (17 Dec 2026)

The owner: "Run a big test. Test it over the last two seasons to find out how much money you would have
made. Then we can see if it is worth it."

So this plays the tonight profile forward, day by day, over 2024/25 and 2025/26:

  * the probability is the market's, de-margined from Pinnacle's closing price (3.8);
  * only lines whose fair price sits in the 1.25-3.00 band the profile offers;
  * only when the soft bookmaker already pays 3 % over that fair price (3.17's single floor);
  * one bet a day, the likeliest of the lines that pass;
  * and the ladder of 3.18: one leg on each of several other matches, each leg itself beating its own
    fair price by the same 3 %, three to five legs, the joint probability never under 25 %;
  * 40 kr flat, 1X2 and over/under 2.5.

It also plays the OLD floor (0.90 of fair, which is what shipped until 16 Dec) over exactly the same days,
because the question "is it worth it" only means something against the alternative.

Two price modes, and the difference between them is the honest uncertainty in this test:
  open  - Bet365's opening price against Pinnacle's CLOSING price. This is how the earlier research
          measured it, and it is the shape of the real bet (Jarvis posts hours before kick-off), but it
          credits Jarvis with knowing where the market would end up, which it does not.
  close - Bet365's closing price against Pinnacle's closing price. No lookahead at all. The conservative
          number, and the floor under the claim.

usage: python3 research/tonight_backtest.py
"""
import csv
import glob
import json
import math
import os
from collections import defaultdict

HIST = "/home/claude/hist/history/football"
HERE = os.path.dirname(os.path.abspath(__file__))
SEASONS = ("2425", "2526")
STAKE = 40.0
EDGE = 0.03            # 3.17's floor: the price must beat the fair price by this
OLD_RATIO = 0.90       # what shipped until 16 Dec 2026
BAND = (1.25, 3.00)    # tonight.fairRange

# football-data division codes, with the leagues of tonight.leagues marked
DIVS = {"E0": "England - Premier League", "E1": "England - Championship",
        "SP1": "Spain - La Liga", "SP2": "Spain - Segunda",
        "D1": "Germany - Bundesliga", "D2": "Germany - 2. Bundesliga",
        "I1": "Italy - Serie A", "I2": "Italy - Serie B",
        "F1": "France - Ligue 1", "F2": "France - Ligue 2",
        "N1": "Netherlands - Eredivisie", "B1": "Belgium - Pro League",
        "P1": "Portugal - Primeira Liga", "SC0": "Scotland - Premiership",
        "G1": "Greece - Super League", "T1": "Turkey - Super Lig"}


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


def day(d):
    p = d.split("/")
    return "%s-%s-%s" % (p[2] if len(p[2]) == 4 else "20" + p[2], p[1], p[0])


def candidates(mode):
    """Every line of the two seasons: (date, match id, div, soft price, fair price, probability, won)."""
    soft_1x2 = ("B365H", "B365D", "B365A") if mode == "open" else ("B365CH", "B365CD", "B365CA")
    soft_ou = ("B365>2.5", "B365<2.5") if mode == "open" else ("B365C>2.5", "B365C<2.5")
    for season in SEASONS:
        for path in sorted(glob.glob(os.path.join(HIST, "%s_*.csv" % season))):
            for r in csv.DictReader(open(path, encoding="utf-8-sig", errors="replace")):
                res, dv, dt = r.get("FTR"), r.get("Div"), r.get("Date")
                if not (res and dv and dt):
                    continue
                mid = "%s|%s|%s|%s" % (day(dt), dv, r.get("HomeTeam"), r.get("AwayTeam"))
                sharp = [f(r.get(k)) for k in ("PSCH", "PSCD", "PSCA")]
                soft = [f(r.get(k)) for k in soft_1x2]
                if all(sharp) and all(soft):
                    pr = novig(sharp)
                    for i, out in enumerate("HDA"):
                        yield day(dt), mid, dv, soft[i], 1 / pr[i], pr[i], res == out
                sh = [f(r.get(k)) for k in ("PC>2.5", "PC<2.5")]
                so = [f(r.get(k)) for k in soft_ou]
                try:
                    tot = int(r["FTHG"]) + int(r["FTAG"])
                except (KeyError, TypeError, ValueError):
                    continue
                if all(sh) and all(so):
                    pr = novig(sh)
                    for i, won in enumerate((tot > 2.5, tot < 2.5)):
                        yield day(dt), mid, dv, so[i], 1 / pr[i], pr[i], won


# tonight.ladder of decision.py 3.18
LEG_MIN_PROB, MIN_JOINT, MIN_LEGS, MAX_LEGS = 0.65, 0.25, 3, 5


def passing(rows, ratio):
    """Every line that the profile would offer, kept by day."""
    by = defaultdict(list)
    for date, mid, dv, price, fair, p, won in rows:
        if BAND[0] <= fair <= BAND[1] and price >= fair * ratio:
            by[date].append({"mid": mid, "div": dv, "price": price, "fair": fair, "prob": p, "won": won})
    return by


def one_a_day(rows, ratio):
    """The profile's own choice: of the lines that pass, the likeliest one, once per day."""
    out = []
    for date, lines in sorted(passing(rows, ratio).items()):
        b = max(lines, key=lambda x: x["prob"])
        out.append(dict(b, date=date))
    return out


def ladders(rows, ratio):
    """3.18's ladder: one leg on each of several matches, every leg already beating its own fair price,
    the likeliest first, stopping before the joint probability falls through the floor. The match of the
    day's single is left out, as the engine leaves it out."""
    out = []
    for date, lines in sorted(passing(rows, ratio).items()):
        single = max(lines, key=lambda x: x["prob"])
        best, seen = [], {single["mid"]}
        for b in sorted(lines, key=lambda x: -x["prob"]):
            if b["mid"] in seen or b["prob"] < LEG_MIN_PROB:
                continue
            seen.add(b["mid"])
            best.append(b)
        chosen, joint = [], 1.0
        for b in best:
            if len(chosen) >= MAX_LEGS or joint * b["prob"] < MIN_JOINT:
                break
            chosen.append(b)
            joint *= b["prob"]
        if len(chosen) < MIN_LEGS:
            continue
        price = 1.0
        for b in chosen:
            price *= b["price"]
        out.append({"date": date, "div": "ladder", "legs": len(chosen), "price": price,
                    "fair": 1 / joint, "prob": joint, "won": all(b["won"] for b in chosen)})
    return out


def report(bets):
    if not bets:
        return {"bets": 0}
    staked = STAKE * len(bets)
    profit = sum(STAKE * (b["price"] - 1) if b["won"] else -STAKE for b in bets)
    won = sum(b["won"] for b in bets)
    # the swings: running balance, its worst fall from a peak, and the longest run of losses
    bal = peak = draw = run = worst_run = 0.0
    curve = {}
    for b in bets:
        bal += STAKE * (b["price"] - 1) if b["won"] else -STAKE
        peak = max(peak, bal)
        draw = min(draw, bal - peak)
        run = 0 if b["won"] else run + 1
        worst_run = max(worst_run, run)
        curve[b["date"][:7]] = round(bal, 2)
    mean_price = sum(b["price"] for b in bets if b["won"]) / won if won else 0
    se = math.sqrt((won / len(bets)) * (1 - won / len(bets)) * mean_price ** 2 / len(bets))
    return {"bets": len(bets), "hitRate": round(100 * won / len(bets), 1),
            "staked": round(staked, 2), "profit": round(profit, 2),
            "roi": round(100 * profit / staked, 2), "roiSE": round(100 * se, 2),
            "meanPrice": round(sum(b["price"] for b in bets) / len(bets), 3),
            "worstFall": round(draw, 2), "longestLosingRun": int(worst_run),
            "byMonth": curve}


def coverage():
    """How many matches each month actually carry both a sharp and a soft price. A month with none is a
    month this test says nothing about, and the archive stops carrying prices partway through 2025/26."""
    have, tot = defaultdict(int), defaultdict(int)
    for season in SEASONS:
        for path in sorted(glob.glob(os.path.join(HIST, "%s_*.csv" % season))):
            for r in csv.DictReader(open(path, encoding="utf-8-sig", errors="replace")):
                if not r.get("Date"):
                    continue
                m = day(r["Date"])[:7]
                tot[m] += 1
                if r.get("PSCH") and r.get("B365H"):
                    have[m] += 1
    months = {m: {"matches": tot[m], "withPrices": have[m]} for m in sorted(tot)}
    priced = [m for m in sorted(tot) if have[m]]
    return {"byMonth": months, "firstMonthWithPrices": priced[0] if priced else None,
            "lastMonthWithPrices": priced[-1] if priced else None,
            "matches": sum(tot.values()), "matchesWithPrices": sum(have.values())}


def main():
    out = {"note": "The tonight profile of decision.py 3.17 played day by day over 2024/25 and 2025/26. "
                   "Probability and fair price from Pinnacle's de-margined CLOSING price; the bet is taken "
                   "at Bet365, which stands in for Svenska Spel and BetMGM. One bet a day, %.0f kr flat, "
                   "1X2 and over/under 2.5, fair price between %.2f and %.2f." % (STAKE, *BAND),
           "caveats": [
               "Bet365 is not one of his bookmakers. Svenska Spel measured 5.2 % above the market mean on "
               "the lines he can take, so this is a fair but not an exact stand-in.",
               "'open' credits Jarvis with Pinnacle's CLOSING price as the fair price while taking "
               "Bet365's opening one. In the real run Jarvis only has Pinnacle's live price, which is less "
               "accurate, so 'close' - same moment on both sides - is the conservative read.",
               "Only lines a bookmaker priced are in here. Cards, corners and player shots, which Jarvis "
               "offers as prices to check by hand, are not.",
               "Flat stakes, no compounding, no account limits, and every bet assumed placed.",
               "COVERAGE: the archive carries Pinnacle's closing price for all of 2024/25 but only to "
               "about January 2026 of 2025/26, thinning from November. So this is one full season plus "
               "roughly half of the next, not two full seasons."],
           "stake": STAKE, "seasons": list(SEASONS), "coverage": coverage(), "modes": {}}
    for mode in ("open", "close"):
        rows = list(candidates(mode))
        new = one_a_day(rows, 1 + EDGE)
        old = one_a_day(rows, OLD_RATIO)
        lad = ladders(rows, 1 + EDGE)
        by_season = {}
        for s, lo, hi in (("2024/25", "2024-07", "2025-07"), ("2025/26", "2025-07", "2026-07")):
            by_season[s] = report([b for b in new if lo <= b["date"][:7] < hi])
        out["modes"][mode] = {"singles": report(new), "ladders": report(lad),
                              "rule_before_16_dec": report(old), "bySeason": by_season,
                              "bothTogether": report(sorted(new + lad, key=lambda b: b["date"]))}
    json.dump(out, open(os.path.join(HERE, "tonight_backtest.json"), "w"), indent=1)
    for mode, d in out["modes"].items():
        n, o, l = d["singles"], d["rule_before_16_dec"], d["ladders"]
        print("%-6s stegar: %4d st, %4.1f %% hit, %+8.0f kr (%+.2f %% +- %.2f), snittodds %.2f"
              % (mode, l["bets"], l["hitRate"] or 0, l["profit"], l["roi"] or 0, l["roiSE"] or 0,
                 l["meanPrice"] or 0) if l["bets"] else "%-6s stegar: inga" % mode)
        print("%-6s 3.17: %4d bets, %4.1f %% hit, %+8.0f kr (%+.2f %% +- %.2f) | before: %4d bets, "
              "%4.1f %% hit, %+8.0f kr (%+.2f %%)"
              % (mode, n["bets"], n["hitRate"], n["profit"], n["roi"], n["roiSE"],
                 o["bets"], o["hitRate"], o["profit"], o["roi"]))
        print("       worst fall %+.0f kr, longest losing run %d" % (n["worstFall"], n["longestLosingRun"]))


if __name__ == "__main__":
    main()
