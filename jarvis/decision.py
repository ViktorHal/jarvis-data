"""J.A.R.V.I.S. decision pipeline v2.0 (deterministic, stdlib only).

model.py v1.1 prices a match. This module turns those prices into decisions.
Neither file lets the LLM set or move a probability: the LLM supplies
structured inputs, data flags and market prices, then writes the narrative.

Pipeline per line:  model p -> interval (logit-normal) -> min odds -> gates -> products

Two rule sets live side by side so they can be compared on the same lines:
  v1  the old rules, now in code: edge >= 3% at p, EV at the +-3/5/8 pp band >= -2%
  v2  one rule: minOdds = max((1+edge)/p, 1/p_q), p_q = the 20th percentile of p
The rule set in config["mode"] decides what is posted and which minOdds is stored:
  "shadow" -> v1 posts and v1 minOdds is stored; v2 is stored alongside for comparison
  "active" -> v2 posts and v2 minOdds is stored

Caution: until the interval is shown to be calibrated (config["intervalCalibrated"]),
p_q is a cautious bound, not a literal "80% probability of positive EV".

CLI
  python3 decision.py run input.json      -> JSON: match fields to merge, candidates, products
  python3 decision.py verify input.json   -> re-runs stored inputs, reports any mismatch
  python3 decision.py slip slip.json      -> joint price and minOdds for a slip
  python3 decision.py evaluate graded.json-> blend shadow test, calibration, sample sizes
"""
import hashlib, json, math, os, re, sys
from datetime import datetime
from statistics import NormalDist

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import model  # noqa: E402  (v1.1 baseline, unchanged)
try:  # shadow model 1.2 (P2): optional, never used for decisions
    import model12
except Exception:  # missing or broken shadow model must never stop production
    model12 = None
try:  # hockey model 1.2 (production for hockey from 26 Nov 2026 when its inputs are present; 1.1 is the fallback)
    import hockey12
except Exception:  # a missing or broken hockey12.py falls back to 1.1, recorded per match
    hockey12 = None

VERSION = "3.18"

DEFAULT_CONFIG = {
    "mode": "shadow",                 # "shadow" | "active"
    "edge": 0.03,                     # required edge at the point estimate
    "quantile": 0.20,                 # cautious quantile for the v2 rule
    "intervalCalibrated": False,      # set True only after coverage has been checked
    # Effective sample size per data tier. Chosen so the q10-q90 range at p = 0.5 equals the
    # old +-3/5/8 pp bands: n = p(1-p) * (z90 / half-width)^2. Unlike the bands, it scales with p.
    "nEff": {"A": 456, "B": 164, "C": 64, "M": 20000},   # M (3.8): Pinnacle's no-vig price, anchored rows
    "gapMax": 0.08,                   # max |model - no-vig market| before a line is blocked
    "qualityMin": 55,
    "trial": {"edge": 0.05, "qualityMin": 60},
    "minStartMinutes": 30,
    # 3.8 MARKET ANCHOR (owner, 27 Nov 2026, after research/value_backtest.py: over 23,335 matches the model's own
    # value bets lost 6.7-8.8% at Bet365 and Pinnacle's no-vig price beat the model on log-loss in every season, so
    # the best blend weight for the model was 0). Where a complete Pinnacle set exists, Pinnacle's no-vig probability
    # IS the probability (the model's is kept as probModel); a line whose only price is Pinnacle's is never a value
    # single (he cannot bet at Pinnacle): it is worth playing only if one of his bookmakers pays minOdds. Goal markets of
    # an anchored football match leave the check/combo/builder pools (soft bookmakers price them below fair).
    "marketAnchor": True,
    "maxPerEvent": 2,                 # 3.6 (owner, 26 Nov 2026 evening): at most two products per match, so the picks spread
                                      # over the whole slate (ten products on NEC - Rennes was too many)
    "maxNewPerRun": None,             # no cap on how many bets a run may post (owner's decision)
    "sports": {"football": "on", "hockey": "on", "basketball": "off"},
    "hockeyModel": "1.2",             # owner, 26 Nov 2026; "1.1" switches hockey back to the old model
    "goalFamilies": ["Match result", "Double chance", "Total goals", "Both teams to score", "Team goals"],
    "v1": {"band": {"A": 0.03, "B": 0.05, "C": 0.08, "M": 0.0}, "evLowMin": -0.02, "legEv": 0.02},
    "acca": {"legOdds": [1.20, 1.60], "total": [15, 30], "legs": [4, 10], "legEv": 0.02},
    "builder": {"odds": [2.5, 8.0], "maxLegs": 3},
    "tiers": {"safe": [1.30, 1.70, 0.70], "value": [1.70, 3.50], "long": [4.0, 10.0, 0.05]},
    "closeMinutes": 60,
    # Product profile (owner, 26 Nov 2026). "value": every single that passes the value rules, any tier, plus the
    # acca and builders (the original behaviour). "hitrate": only bets that are LIKELY to win AND pass the same
    # value rules: singles with model probability >= minProb in the safe/value tiers, builders only when their
    # joint probability >= builderMinProb, no long shots, no acca. Probabilities, minimum prices and the value
    # rules themselves are identical in both profiles; the profile only chooses which passing lines are shown.
    "profile": "value",
    # 3.6: goal builders only at a 45% joint chance with both legs at least 2 points above the market (the old 30% gave
    # one long-odds builder on every match); at most three multi-match combos per run
    "hitrate": {"minProb": 0.60, "tiers": ["safe", "value"], "builderMinProb": 0.45, "builderLegGap": 2.0, "acca": False,
                # 3.2 (owner, 26 Nov 2026): likely bets with no public price to compare with (shots, corners, cards,
                # team goals...): posted as "check at BetMGM" with Jarvis' minimum price; likely multi-match combos
                # and same-match builders with a player leg. Never added when the model disagrees with the market
                # by more than gapMax on another line of the same family in that match.
                "extras": True,
                # no quotas (owner, 26 Nov 2026): every line that meets the bar is shown; only near-duplicates are
                # merged (one line per market group per match, since e.g. over 0.5 and over 1.5 team goals are the
                # same bet twice), and a match is used in one combo at most
                "check": {"minProb": 0.65, "minOdds": [1.25, 1.65]},
                "combo": {"legMinProb": 0.75, "legMinOdds": 1.12, "minJoint": 0.50, "maxLegs": 3, "max": 3},
                "playerBuilder": {"goalMinProb": 0.75, "playerMinProb": 0.65, "minJoint": 0.45, "odds": [1.6, 3.5]},
                # 3.6: lines a bookmaker actually offers. Unpriced corners/cards lines far from the expected count (under
                # 12.5 corners when 9.6 are expected) are near-certain on paper but rarely on offer: only lines within
                # this distance of the model's expectation are used
                "lineWindow": {"Corners": 2.0, "Team corners": 1.5, "Cards": 1.5},
                # 3.9: and only lines a bookmaker actually quotes. Pinnacle's own corner markets on 27 Nov 2026
                # (117 matches) ran 8.5-11.5 with 9.5/10/10.5 most common; 12.5 did not appear once, and the owner
                # found "over 12.5 corners" and "over 6.5 cards" missing at all three of his bookmakers. The cards
                # and team-corner ranges are from what he reported seeing, not from a feed; bookfit.py refines
                # them from his own log as it fills.
                "offerLines": {"Corners": [8.5, 11.5], "Team corners": [2.5, 5.5], "Cards": [2.5, 5.5]}},
    # 3.6: strong favourites list (owner): the most likely result/goal line per match, shown with its minimum price.
    # A list, not a recommendation: such lines are usually priced fairly, so they rarely pass the value rules.
    "favourites": {"minProb": 0.60, "maxProb": 0.92, "max": 15, "groups": ["Match result"]},
    # 3.9 PRICE HUNT (research/line_drift.json, 24,581 matches, 1X2 at fair odds 3-8 with the soft price at or
    # above Pinnacle's fair price). Beating that fair price on its own is worth almost nothing - 2,832 bets,
    # closing-line value +0.3%. Requiring that Pinnacle's own de-margined price has moved TOWARD the pick turns it
    # into the only edge measured here, and the more it has moved the better:
    #     move >= 0      1,183 bets  +16.5% ROI  CLV  +8.1%
    #     move >= 0.01     537 bets  +22.8% ROI  CLV +13.3%   <- driftMin
    #     move >= 0.02     260 bets  +26.2% ROI  CLV +18.5%
    #     move >= 0.03     124 bets  +52.1% ROI  CLV +24.3%
    # driftMin is 0.01 (one point) rather than 0.02 because the backtest saw the whole opening-to-closing move
    # while a scan sees only the part that has happened since the robot first priced the match; the ladder above
    # is monotone, so a smaller threshold costs edge but loses no evidence. Biggest mover first, so the strongest
    # signals are at the top of the list. Four of five seasons positive at every level; the part-season 2025/26
    # was negative on money while its closing-line value stayed positive.
    "hunt": {"fair": [3.0, 8.0], "driftMin": 0.01, "max": 24,
             "groups": ["Match result", "Moneyline (incl. OT)"]},
    # 3.10 GRID ANCHOR (research/market_grid.json). Pinnacle quotes 1X2 and the totals around 2.5-3.5, so after
    # 3.8 the model still priced over 1.5, both teams to score, team goals and every builder leg in the very same
    # match where its view of over 2.5 had been overruled. Instead the two goal rates are now fitted to Pinnacle's
    # own de-margined prices and that grid prices the rest. Measured on Pinnacle's slate of 27 Nov 2026: the
    # fitted grid came within 0.8 points of Pinnacle's price on lines it was not fitted to (over 1.5, 3.5, 4.5),
    # where the model was 4.0-5.6 points out. cv is the extra spread the market's own distribution has over
    # independent Poisson (0.25 fitted on those lines; 0 is the plain grid).
    # 3.16: the hockey grid. Same idea as marketGrid, fitted to the moneyline and the final totals.
    "hockeyGrid": {"on": True, "maxResidual": 0.02},
    "marketGrid": {"cv": 0.25, "maxResidual": 0.02},
    # 3.14 A VERIFIED PRICE, OR NOTHING (owner, 29 Nov 2026: "I am expected to do far too much. Check a pile of
    # bets. Check the odds at all three. Tick off whether I played them. It is far too much.")
    #
    # On 29 Nov Jarvis posted sixteen products and every one of them said "check the price". Six reached a final
    # call, all six were right, and not one could be played: Lyon, Gil Vicente, Hoffenheim, Antwerp, Palace and
    # Roma were all marked price_below_min. They were near-certainties - "Besiktas to score", "over 1.5 goals" -
    # at fair odds 1.21 to 1.34, needing 1.25 to 1.33 from a Swedish bookmaker. At those odds the margin takes
    # the whole overlay, so they are not long shots that missed, they are structurally unplayable. A 6 of 6 hit
    # rate that returns nothing measures nothing, and the price check fell on him every single time.
    #
    # So: a line is offered only when a bookmaker he has an account at ALREADY pays the minimum. No product
    # asks him to go and look, which also removes typing the price in and marking what he played. The window
    # comes from research/where_is_the_edge.json (125,000 lines): a soft price at or above fair + 3% returned
    # +6.2% over 12,163 bets, but only about a tenth of lines ever qualify, and at odds under 1.4 only 7.6% do,
    # while above fair 3.5 the return is flat. minOdds is the floor on the price he would take; maxFair the
    # ceiling on the line's own fair price.
    #
    # The cost is honest: far fewer bets, some days none at all. On the board of 29 Nov it turned sixteen price
    # checks into one ready bet - Espanyol at Svenska Spel 2.07 against Pinnacle's fair 2.02, with Pinnacle
    # moving 2.3 points toward it. That is the trade he chose: few but finished.
    #
    # THE FLOOR WAS WRONG AND IS NOW 1.20 (30 Nov 2026). It started at 1.50, taken from how RARELY a short
    # line is ever playable (7.6% under 1.4), which was the wrong basis the moment the price check stopped
    # costing him anything. He objected - "isn't it all the same what the odds were? I win money on all six" -
    # and research/odds_floor.json measured it: among the only lines 3.14 offers at all, where the soft price
    # already beats the sharp fair price by 3%, flat stakes returned, by the price actually on offer
    #     1.20-1.30      24 bets  +10.2%        1.70-2.00   1,847 bets  +10.1%
    #     1.30-1.40      53 bets   +3.6%        2.00-2.50   2,587 bets   +2.4%
    #     1.40-1.50     119 bets  +17.2%        2.50-3.50   2,888 bets  +13.4%
    #     under 1.50    199 bets  +12.75% (SE 3.86, t 3.30)
    #     1.50 and over 11,956 bets +6.15% (SE 1.44)        3.50-5.00   2,274 bets   +1.6% (SE 3.6)
    #                                                       5.00 and up 1,667 bets   +0.8% (SE 6.0)
    # So a short line whose price beats fair is the BEST bucket, not the worst, and the floor was discarding
    # it. What ruins short odds is a price BELOW fair, which the cushion already refuses - on 29 Nov Bet365
    # paid 1.25 on Lyon over 1.5 where fair was 1.31, so that bet lost 4.5% in expectation and still won.
    # 1.20 is kept as a no-evidence boundary, not a measured one: below it the history holds 3 bets, and one
    # loss there needs ten wins to repair. The ceiling of 3.50 stands, because above it the return is
    # indistinguishable from zero.
    # THE CEILING IS A LADDER, NOT A WALL (30 Nov -> 4 Dec 2026). It began as a flat refusal above fair 3.50,
    # from two coarse buckets where the return above 3.50 could not be told from zero. On 4 Dec the board had
    # 57 lines priced by his own bookmakers, three cleared the 3% cushion, and the ceiling refused all three -
    # the only bets of the day. research/overlay_bands.json splits the same history by fair price AND by how
    # far the soft price sits above fair, which the coarse buckets could not:
    #     fair 1.2-3.5   over 3-7%   3,188 bets   +6.2%  (t 2.67)
    #     fair 1.2-3.5   over 7-12%  1,311 bets   +7.9%  (t 2.17)
    #     fair 1.2-3.5   over 12%+     749 bets  +24.5%  (t 4.48)
    #     fair 3.5-6     over 3-7%   1,145 bets  -11.2%  (t -2.14)   <- the worst cell there is
    #     fair 3.5-6     over 7-12%    611 bets   +1.6%  (t 0.20)
    #     fair 3.5-6     over 12%+     524 bets  +24.1%  (t 2.40)
    #     fair 6+        every band              nothing measurable, standard errors of 17-22 points
    # So the required overlay GROWS with the price: 3% up to fair 3.5, 12% from 3.5 to 6, and above fair 6
    # nothing is offered, because there the sharp price itself is thin and "fair" cannot be trusted. A
    # generous price on an outsider is a different bet from a generous price on a near coin-flip, and a flat
    # ceiling could not tell them apart. All three lines of 4 Dec stay refused, correctly: the Monza draw at
    # 5.1 against a fair 4.9 is a 4% overlay at fair 3.5-6, the losing cell.
    "verifiedOnly": {"on": True, "minOdds": 1.20, "maxFair": 6.0, "bands": [[3.5, 0.03], [6.0, 0.12]]},
    # Profile "tonight" (3.15, the owner's decision of 16 Dec 2026 after twelve days of not opening Jarvis):
    # one pick a day chosen by how LIKELY it is rather than by whether it beats the market. The whole
    # reasoning, and its honest cost, is in tonight_products below.
    # fairRange is the whole character of the pick, and the first attempt got it wrong: ranking purely by
    # probability chose "Al-Hilal to score" at 96.8% and fair odds 1.03, which is boring in a new way and
    # pays nothing. The band is on the FAIR price, so it holds whether or not a bookmaker price is known:
    # 1.25 to 3.00 is a 33-80% chance, which is where the things he named live - over 1.5 goals at about
    # 1.28, over 3.5 cards at about 1.6, a two-leg combo at about 1.8.
    "tonight": {"fairRange": [1.25, 3.00],
                # 16 Dec 2026, the owner: "I can't keep up any more... nobody can hold two limits in their
                # head." He was right. Until now this was 0.90 - a floor set so that there would be a pick
                # every day, which meant the number printed on his widget was NOT the number that makes
                # money. He had two: 1.29 to have a bet, 1.47 to have a bet worth having. So there is one
                # number now, and it is the one that pays: the fair price plus the same 3 % edge every
                # other profile asks for (research/odds_floor.json, 12,155 bets, +6.3 % flat). The cost is
                # that most days have no pick at all, which he agreed to.
                "minRatio": 1.03,
                "withinHours": 18,      # it says "today" on his Home Screen, so it kicks off today
                "shortlist": 4,         # runners-up for the widget's larger sizes; never bets
                "unpricedPenalty": 0.08,  # how much likelier an unpriced pick must be to beat a priced one
                "perDay": 1, "perMatch": 1, "combos": True, "comboPool": 4, "comboMinProb": 0.34,
                # The ladder: one leg on each of several matches tonight, the way the tipsters he follows
                # post them ("8 CL matches: 4 over 2.5, 3 over 1.5, one BTTS"). Legs on different matches
                # are independent, so the joint probability is the product and the price multiplies with it.
                # The floor is what keeps it honest: at 30% it comes in about once in three tries, which is
                # the "rimligt att vinna" he asked for, not a lottery ticket at 4%.
                # 0.65 and 0.25 were measured against a thin Tuesday slate: at 0.70/0.30 the ladder was
                # empty on an evening that had three honest legs. 0.25 is about one win in four.
                "ladder": {"on": True, "minLegs": 3, "maxLegs": 5, "legMinProb": 0.65, "minJoint": 0.25,
                           "families": ["Total goals", "Both teams to score",
                                        "Team goals", "Double chance", "Match result"]},
                "allowUnpriced": True,  # cards, corners and player props have no Swedish feed: he checks one
                # Ranking by probability alone put the first pick on Borac Banja Luka - Riga FC at 80.0%
                # while Crvena Zvezda - Trabzonspor sat at 79.7% and a Premier League match a point below.
                # Within a band this narrow the probabilities are a coin toss, and the point of this profile
                # is a bet he will enjoy watching, so a match he has heard of wins a near-tie. This is a
                # preference about enjoyment, not a claim about edge, and it never moves a probability.
                "bucket": 0.02,         # probabilities inside this are treated as equal
                "leagues": ["England - Premier League", "Spain - La Liga", "Italy - Serie A",
                            "Germany - Bundesliga", "France - Ligue 1", "UEFA - Champions League",
                            "UEFA - Europa League", "UEFA - Conference League", "England - Championship",
                            "Sweden - SHL", "Sweden - Allsvenskan", "NHL"]},
    # 3.11 THE MOVEMENT EXCEPTION (owner, 28 Nov 2026: "choose for yourself about the margin; think that he should
    # make money"). Jarvis' standing rule is a 3% cushion over fair - a price that is positive expected value by
    # the market's own reckoning. On lines the market is MOVING toward, that cushion costs more than it earns:
    # insisting on it leaves almost nothing to bet, because a soft bookmaker rarely beats Pinnacle's fair price on
    # a line the sharp money has already taken. Three independent samples, all with the movement filter and a
    # price down to 2% BELOW fair (research/line_drift.json, research/line_drift_totals.json):
    #     1X2, fair 3-8      622 bets  +16.4% ROI  CLV +14.7%
    #     1X2, fair 1.3-3    202 bets   +9.3% ROI  CLV  +9.0%
    #     over/under 2.5     470 bets   +5.8% ROI  CLV  +6.9%
    # Without the movement filter the same relaxation is clearly negative (2,243 bets, -5.7% ROI, CLV -1.4%), so
    # the exception hangs on the movement and on nothing else. It applies only where the probability comes from the
    # market (anchored, directly or through the fitted grid) and the market has moved at least `min` toward the
    # pick; everywhere else the 3% cushion stands untouched. Those rows carry driftEdged: true, so the weekly
    # report can judge exactly these bets and the owner can see why the minimum is lower than usual.
    "driftEdge": {"min": 0.02, "edge": -0.02},
}

SPORT_KEY = {"football": "football", "ice hockey": "hockey", "hockey": "hockey",
             "basketball": "basketball"}


def load_config(override=None):
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "decision_config.json")
    if os.path.exists(path):
        try:
            _merge(cfg, json.load(open(path)))
        except Exception as e:  # a bad config must not stop a run; defaults are safe
            print(f"decision_config.json ignored: {e}", file=sys.stderr)
    if override:
        _merge(cfg, override)
    return cfg


def _merge(a, b):
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            _merge(a[k], v)
        else:
            a[k] = v


# ---------------------------------------------------------------- basic maths
def ceil2(x):
    return math.ceil(round(x * 100, 9)) / 100


def ev(p, odds):
    """Expected value per unit stake."""
    return p * odds - 1


def logit(p):
    return math.log(p / (1 - p))


def sigmoid(x):
    return 1 / (1 + math.exp(-x))


def line_key(group, selection):
    return re.sub(r"[^A-Za-z0-9]+", "_", f"{group}__{selection}")[:120]


# ---------------------------------------------------------------- data quality
LINEUP_PENALTY = {"confirmed": 0, "probable": 5, "unknown": 12, "n/a": 0}


def data_quality(flags):
    """0-100 from structured facts the LLM reports (it never sets the number itself).
    flags: defaulted (inputs filled with defaults), stale (inputs older than 48 h),
    lineup (confirmed/probable/unknown/n/a), refereeKnown (True/False/None),
    priceSources (independent public prices found), primarySource (stats from a primary site)."""
    f = flags or {}
    s = 100
    s -= 8 * int(f.get("defaulted", 0))
    s -= 6 * int(f.get("stale", 0))
    s -= LINEUP_PENALTY.get(f.get("lineup", "unknown"), 12)
    if f.get("refereeKnown") is False:
        s -= 6
    if int(f.get("priceSources", 0)) < 2:
        s -= 10
    if not f.get("primarySource", True):
        s -= 10
    return max(0, min(100, s))


def data_tier(dq):
    return "A" if dq >= 80 else "B" if dq >= 60 else "C"


# ---------------------------------------------------------------- uncertainty
def quantile(p, n_eff, q):
    """q-quantile of p under a logit-normal with delta-method spread 1/sqrt(n p (1-p))."""
    p = min(max(p, 1e-4), 1 - 1e-4)
    se = 1 / math.sqrt(n_eff * p * (1 - p))
    return sigmoid(logit(p) + NormalDist().inv_cdf(q) * se)


def prob_summary(p, tier, cfg):
    n = cfg["nEff"][tier]
    return {"pMean": p, "pLow": quantile(p, n, 0.10), "pQ": quantile(p, n, cfg["quantile"]),
            "pHigh": quantile(p, n, 0.90), "nEff": n}


def v1_band(p, tier, cfg):
    b = cfg["v1"]["band"][tier]
    return max(p - b, 0.001), min(p + b, 0.999)


# ---------------------------------------------------------------- minimum odds
def min_odds_v1(p, tier, cfg):
    """The old rules' real threshold: edge at p AND EV >= -2% at the band's low end.
    (The HUD used to show only the first part, so it could disagree with the server.)"""
    lo, _ = v1_band(p, tier, cfg)
    return ceil2(max((1 + cfg["edge"]) / p, (1 + cfg["v1"]["evLowMin"]) / lo))


def min_odds_v2(p, p_q, cfg):
    return ceil2(max((1 + cfg["edge"]) / p, 1 / p_q))


def verdict(p, min_odds, odds):
    """Same rule as the HUD: ok at or above minOdds, thin if EV at p >= 0, else no."""
    if odds is None or not odds >= 1.01:
        return "check"
    if odds >= min_odds:
        return "ok"
    return "thin" if ev(p, odds) >= 0 else "no"


# ---------------------------------------------------------------- market reference
def novig(prices):
    inv = [1 / o for o in prices]
    s = sum(inv)
    return [x / s for x in inv]


def _partitions(markets):
    """Complete outcome sets whose prices can be de-margined together."""
    by_group, parts = {}, []
    for x in markets:
        by_group.setdefault(x["group"], []).append(x["selection"])
    whole = ("Match result", "60-minute result", "Moneyline (incl. OT)", "Moneyline",
             "Both teams to score", "Half with most goals", "Puck line")
    for g, sels in by_group.items():
        if g in whole:
            parts.append([(g, s) for s in sels])
        elif g in ("Total goals", "Total goals (60 min)", "Corners", "Cards", "Total points"):
            lines = {}
            for s in sels:
                m = re.match(r"(Over|Under) (.+)$", s)
                if m:
                    lines.setdefault(m.group(2), []).append((g, s))
            parts += [v for v in lines.values() if len(v) == 2]
    return parts


def market_probs(markets, market_odds):
    """No-vig market probability per line key, where a complete set of prices exists.
    Double chance and draw no bet are derived from the de-margined match result."""
    out = {}
    for part in _partitions(markets):
        keys = [line_key(g, s) for g, s in part]
        prices = [market_odds.get(k) for k in keys]
        if all(isinstance(o, (int, float)) and o > 1 for o in prices):
            for k, p in zip(keys, novig(prices)):
                out[k] = p
    mr = [x for x in markets if x["group"] == "Match result"]
    if len(mr) == 3 and all(line_key("Match result", x["selection"]) in out for x in mr):
        h, d, a = (out[line_key("Match result", x["selection"])] for x in mr)
        hn, an = mr[0]["selection"], mr[2]["selection"]
        out[line_key("Double chance", f"{hn} or draw")] = h + d
        out[line_key("Double chance", f"{an} or draw")] = a + d
        out[line_key("Double chance", f"{hn} or {an}")] = h + a
        out[line_key("Draw no bet", hn)] = h / (h + a)
        out[line_key("Draw no bet", an)] = a / (h + a)
    return out


# ---------------------------------------------------------------- quality score
def quality_score(ev_at_price, status, tier, price_sources, gap, lineup, dq):
    parts = {
        "ev": 0 if ev_at_price is None else round(max(0.0, min(30.0, ev_at_price / 0.10 * 30)), 1),
        "model": {"active": 20, "trial": 10}.get(status, 0),
        "evidence": {"A": 15, "B": 9, "C": 3, "M": 15}[tier],
        "market": (10 if price_sources >= 2 else 5 if price_sources == 1 else 0)
                  + (5 if gap is not None and abs(gap) <= 0.04 else 0),
        "info": {"confirmed": 10, "probable": 6, "n/a": 6}.get(lineup, 2),
        "data": round(dq / 10),
    }
    return round(sum(parts.values())), parts


# ---------------------------------------------------------------- gates
def evaluate_line(p, *, rules, cfg, status, tier, odds, gap, quality, minutes_to_start, sport_on, edge=None):
    """Returns (postable, reasons, min_odds). odds = best known price (BetMGM if entered, else
    the public reference); None means the price must be checked at BetMGM. `edge` overrides the required cushion
    for this line only (3.11: lower on a line the market is moving toward)."""
    cfg = cfg if edge is None else dict(cfg, edge=edge)
    reasons = []
    if not sport_on:
        reasons.append("sport off")
    if status not in ("active", "trial"):
        reasons.append(f"market {status}")
    if minutes_to_start is not None and minutes_to_start < cfg["minStartMinutes"]:
        reasons.append("starts too soon")
    if gap is not None and abs(gap) > cfg["gapMax"]:
        reasons.append(f"model-market gap {gap * 100:+.1f} pp")
    if rules == "v2":
        s = prob_summary(p, tier, cfg)
        mo = min_odds_v2(p, s["pQ"], cfg)
        if odds is not None and odds < mo:
            reasons.append(f"price {odds:.2f} below min {mo:.2f}")
    else:
        mo = min_odds_v1(p, tier, cfg)
        if odds is not None and odds < mo:
            why = "edge" if ev(p, odds) < cfg["edge"] else "EV at band low"
            reasons.append(f"price {odds:.2f} below min {mo:.2f} ({why})")
    if status == "trial" and odds is not None and ev(p, odds) < cfg["trial"]["edge"]:
        reasons.append("trial market needs 5% edge")
    qmin = cfg["trial"]["qualityMin"] if status == "trial" else cfg["qualityMin"]
    if quality < qmin:
        reasons.append(f"quality {quality} < {qmin}")
    return not reasons, reasons, mo


# ---------------------------------------------------------------- score grid (exact goal combos)
def football_lambdas(inp):
    """Mirror of model.football's expected goals; a unit test keeps the two in step."""
    return model.goal_rates(inp)


def leg_predicate(group, selection, hn, an):
    """(i, j) -> bool for goal-market legs, or None if the leg is not on the score grid."""
    s = selection
    if group == "Match result":
        return {hn: lambda i, j: i > j, "Draw": lambda i, j: i == j, an: lambda i, j: j > i}.get(s)
    if group == "Double chance":
        return {f"{hn} or draw": lambda i, j: i >= j, f"{an} or draw": lambda i, j: j >= i,
                f"{hn} or {an}": lambda i, j: i != j}.get(s)
    if group == "Both teams to score":
        return {"Yes": lambda i, j: i > 0 and j > 0, "No": lambda i, j: i == 0 or j == 0}.get(s)
    if group == "Total goals":
        m = re.match(r"(Over|Under) ([0-9.]+)$", s)
        if m:
            L = float(m.group(2))
            return (lambda i, j: i + j > L) if m.group(1) == "Over" else (lambda i, j: i + j < L)
    if group == "Team goals":
        for name, side in ((hn, 0), (an, 1)):
            m = re.match(re.escape(name) + r" over ([0-9.]+)$", s)
            if m:
                L = float(m.group(1))
                return (lambda i, j: i > L) if side == 0 else (lambda i, j: j > L)
    return None


def joint_grid_prob(lh, la, legs, hn, an, rho=None, cv=0.0):
    """Exact probability that every goal leg wins, from the Dixon-Coles grid. None if a leg
    is not a goal market (those combinations stay in shadow until a joint model exists)."""
    preds = [leg_predicate(g, s, hn, an) for g, s in legs]
    if any(p is None for p in preds):
        return None
    return grid_prob(mixed_grid(lh, la, cv, rho), preds)


def grid_prob(g, preds):
    n = len(g)
    return sum(g[i][j] for i in range(n) for j in range(n) if all(f(i, j) for f in preds))


def mixed_grid(lh, la, cv=0.0, rho=None):
    """3.10: the Dixon-Coles score grid with the two goal rates multiplied by a random factor of mean 1 and
    coefficient of variation cv (a three-point discretisation that matches that mean and variance). The market's
    own goal distribution is slightly wider than independent Poisson with the same mean, because the market is
    also uncertain about the rates; cv 0 is the plain grid. Fitted against Pinnacle's own prices: see
    research/market_grid.json."""
    if not cv:
        return model.score_grid(lh, la, rho)
    d = cv * math.sqrt(1.5)
    out = None
    for k, w in ((1 - d, 1 / 6), (1.0, 2 / 3), (1 + d, 1 / 6)):
        g = model.score_grid(max(lh * k, 0.02), max(la * k, 0.02), rho)
        out = [[w * v for v in r] for r in g] if out is None else [[a + w * b for a, b in zip(ra, rb)] for ra, rb in zip(out, g)]
    s = sum(map(sum, out))
    return [[v / s for v in r] for r in out]


def _grid_1x2_totals(g):
    n = len(g)
    H = sum(g[i][j] for i in range(n) for j in range(n) if i > j)
    D = sum(g[i][i] for i in range(n))
    tot = {}
    for i in range(n):
        for j in range(n):
            tot[i + j] = tot.get(i + j, 0.0) + g[i][j]
    return H, D, 1 - H - D, tot


def fit_market_grid(h, d, a, totals, cv=0.0, rho=None):
    """3.10 GRID ANCHOR. Find the two goal rates whose grid best matches Pinnacle's own de-margined prices:
    the 1X2 set (h, d, a) and totals {line: probability of over}. Two parameters against four or more numbers.
    The fitted grid then prices the goal lines Pinnacle does NOT quote - over 1.5, both teams to score, team
    goals, every bet-builder combination - instead of the model, which the market has already overruled on the
    lines it does quote. On Pinnacle's own slate of 27 Nov 2026 the fitted grid came within 0.8 points of
    Pinnacle's price on the lines it was not fitted to, where Jarvis' model was 4-5.6 points out
    (research/market_grid.json). Returns (lam_home, lam_away, residual), the
    residual being the root-mean-square error per price, so that a match quoting many lines is judged like one
    quoting few; or None. Deterministic: a coarse walk on total and supremacy, then finer ones."""
    if not (isinstance(h, float) and isinstance(d, float) and isinstance(a, float)) or not totals:
        return None

    def loss(T, S):
        lh, la = (T + S) / 2, (T - S) / 2
        if lh <= 0.02 or la <= 0.02:
            return 9e9
        H, D, A, tot = _grid_1x2_totals(mixed_grid(lh, la, cv, rho))
        e = (H - h) ** 2 + (D - d) ** 2 + (A - a) ** 2
        for L, p in totals.items():
            e += (sum(v for k, v in tot.items() if k > L) - p) ** 2
        return e

    n_t = 3 + len(totals)
    T, S, best = 2.7, 0.0, None
    for step in (0.8, 0.2, 0.05, 0.01):
        for _ in range(12):
            cands = [(loss(T + i * step, S + j * step), T + i * step, S + j * step)
                     for i in (-1, 0, 1) for j in (-1, 0, 1)]
            e, T2, S2 = min(cands)
            if (T2, S2) == (T, S):
                break
            T, S, best = T2, S2, e
    if best is None:
        best = loss(T, S)
    return (T + S) / 2, (T - S) / 2, math.sqrt(best / n_t)


HOCKEY_GRID_FAMILIES = ("Total goals", "Total goals (60 min)", "Moneyline (incl. OT)",
                        "60-minute result", "Puck line")


def _hockey_probs(lh, la, infl, n=12):
    """One hockey grid: the two sides' chances with overtime included, and the FINAL total's distribution.
    A tie after sixty minutes is settled by exactly one more goal, so the final total is the regulation
    total plus one; the tie states carry the same draw inflation as the result market."""
    ph = pd = 0.0
    totF = {}
    for i in range(n):
        for j in range(n):
            pr = model.pois(i, lh) * model.pois(j, la)
            if i > j:
                ph += pr
            elif i == j:
                pd += pr
            q = pr * (infl if i == j else 1.0)
            k = i + j + (1 if i == j else 0)
            totF[k] = totF.get(k, 0.0) + q
    pa = 1 - ph - pd
    pd *= infl
    s = ph + pd + pa
    sF = sum(totF.values()) or 1.0
    return ph / s, pd / s, pa / s, {k: v / sF for k, v in totF.items()}


def fit_hockey_rates(ml_home, ml_away, totals, infl, share):
    """3.16 HOCKEY GRID ANCHOR. The hockey model prices from goals for and against per game, and on teams
    far from average it runs hot: on Anaheim - Vancouver, 16 Dec 2026, it had over 6.5 goals at 64.9% in
    regulation alone, while Pinnacle's own de-margined price on the same line, overtime included, said
    about 56%. Nothing in the run could see the difference, because Pinnacle's hockey totals were never
    read at all - the only hockey price the feed took was the moneyline.
    So the same trick as 3.10 for football: find the two goal rates whose grid best matches the prices
    Pinnacle does quote - the two-way moneyline and the final totals - and price every other hockey line
    from those rates. Returns (lam_home, lam_away, residual) or None; the residual is the root-mean-square
    error per price, so a match quoting many lines is judged like one quoting few."""
    if not (isinstance(ml_home, float) and isinstance(ml_away, float)) or not totals:
        return None

    def loss(T, S):
        lh, la = (T + S) / 2, (T - S) / 2
        if lh <= 0.05 or la <= 0.05:
            return 9e9
        ph, pd, pa, tot = _hockey_probs(lh, la, infl)
        e = (ph + pd * share - ml_home) ** 2 + (pa + pd * (1 - share) - ml_away) ** 2
        for L, pv in totals.items():
            e += (sum(v for k, v in tot.items() if k > L) - pv) ** 2
        return e

    n_t = 2 + len(totals)
    T, S, best = 6.2, 0.0, None
    for step in (0.8, 0.2, 0.05, 0.01):
        for _ in range(12):
            cands = [(loss(T + i * step, S + j * step), T + i * step, S + j * step)
                     for i in (-1, 0, 1) for j in (-1, 0, 1)]
            e, T2, S2 = min(cands)
            if (T2, S2) == (T, S):
                break
            T, S, best = T2, S2, e
    if best is None:
        best = loss(T, S)
    return (T + S) / 2, (T - S) / 2, math.sqrt(best / n_t)


def combo_quantile(legs_pq, q):
    """legs_pq: [(p, n_eff), ...] for independent legs. Delta method on log P."""
    P = math.prod(p for p, _ in legs_pq)
    var = sum((1 - p) / (n * p) for p, n in legs_pq)
    return P, math.exp(math.log(P) + NormalDist().inv_cdf(q) * math.sqrt(var))


def combo_min_odds(legs_pq, cfg, rules):
    P, Pq = combo_quantile(legs_pq, cfg["quantile"])
    return P, (ceil2((1 + cfg["edge"]) / P) if rules == "v1" else ceil2(max((1 + cfg["edge"]) / P, 1 / Pq)))


# ---------------------------------------------------------------- per-match pipeline
def _minutes_to(start, now):
    from datetime import datetime
    try:
        a = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
        b = datetime.fromisoformat(str(now).replace("Z", "+00:00"))
        return (a - b).total_seconds() / 60
    except Exception:
        return None


def input_hash(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]



# ---------------------------------------------------------------- data requirements per market (2.6)
# Which collected facts each market family needs. "required": the line is not posted while that item
# is missing or marked estimated. "supporting": counts in coverage only. Coverage is reported, never
# used in a probability, a minimum price or the quality score.
GOAL_FAMILIES_ALL = ("Match result", "Double chance", "Draw no bet", "Total goals", "Both teams to score",
                     "Team goals", "Half with most goals")
HOCKEY_TEAM = ("60-minute result", "Moneyline (incl. OT)", "Puck line", "Total goals (60 min)")
DATA_REQUIREMENTS = {
    **{g: {"required": ["F1"], "supporting": ["F1b", "F1c", "price"]} for g in GOAL_FAMILIES_ALL},
    "Corners": {"required": ["F2"], "supporting": ["price"]},
    "Team corners": {"required": ["F2"], "supporting": ["price"]},
    "Cards": {"required": ["F3"], "supporting": ["F4", "price"]},
    "Red card": {"required": ["F3"], "supporting": ["F4"]},
    "Player shots": {"required": ["F5"], "supporting": ["price"]},
    "Player shots on target": {"required": ["F5"], "supporting": ["price"]},
    **{g: {"required": ["H1"], "supporting": ["H1b", "H2", "H3", "price"]} for g in HOCKEY_TEAM},
    "Player shots on goal": {"required": ["H4"], "supporting": ["price"]},
    "Player points": {"required": ["H4"], "supporting": ["price"]},
}
# Five statuses per data point (owner, 25 Nov 2026). Only "verified" counts as data; "unverified"
# (could not be verified, or estimated) is never treated as verified.
STATUSES5 = ("verified", "not_published", "not_available", "unreachable", "unverified")
_LEGACY = {"ok": "verified", "estimated": "unverified"}
_LEGACY_CLASS = {"not_published": "not_published", "unavailable": "not_available", "fetch_failed": "unreachable"}


REPO_MAX_AGE_H = 18   # owner, 26 Nov 2026: a jarvis-data file older than this is never "verified"


def _hours_between(a, b):
    try:
        x = datetime.fromisoformat(str(a).replace("Z", "+00:00"))
        y = datetime.fromisoformat(str(b).replace("Z", "+00:00"))
        return (y - x).total_seconds() / 3600
    except Exception:
        return None


def _norm_status(e, now=None):
    """Provenance entry -> one of STATUSES5. A 'verified' entry without a source is 'unverified', and so is
    one taken from the data repo (repoFetchedAt) more than REPO_MAX_AGE_H hours before `now` or without a
    readable fetch time."""
    st = e.get("status", "verified")
    st = _LEGACY.get(st, st)
    if st == "missing":
        st = _LEGACY_CLASS.get(e.get("class"), "not_available")
    if st not in STATUSES5:
        st = "unverified"
    if st == "verified" and not str(e.get("source") or "").strip():
        st = "unverified"
    if st == "verified" and str(e.get("source") or "").startswith("jarvis-data") and now is not None:
        age = _hours_between(e.get("repoFetchedAt"), now)
        if age is None or age > REPO_MAX_AGE_H or age < -1:
            st = "unverified"
    return st


def _item_state(item, prov, priced_with_set, now=None):
    """-> (status, note). status: one of STATUSES5, or 'unrecorded' when the scan wrote no entry."""
    if item == "price":
        if priced_with_set:
            return "verified", None
        e = prov.get("F6") or prov.get("H5")
        if not isinstance(e, dict):
            return "unrecorded", None
        st = _norm_status(e, now)
        return ("not_available" if st == "verified" else st), e.get("note")   # no complete set on this market
    e = prov.get(item)
    if not isinstance(e, dict):
        return "unrecorded", None
    st = _norm_status(e, now)
    if st == "unverified" and str(e.get("source") or "").startswith("jarvis-data") and e.get("status", "verified") in ("verified", "ok"):
        return st, f"repo file older than {REPO_MAX_AGE_H} h or without fetch time"
    return st, (e.get("basis") or e.get("note")) if st != "verified" else None


H12_REQUIREMENTS = {"required": ["H6"], "supporting": ["H2", "H3", "price"]}


def requirements(group, h12_used=False):
    """Data a market family needs. Hockey team markets priced by 1.2 need H6 (the 1.2 state from the data
    repo) instead of H1, whose goals per game 1.2 does not use."""
    if h12_used and group in HOCKEY_TEAM:
        return H12_REQUIREMENTS
    return DATA_REQUIREMENTS.get(group)


def data_check(group, selection, prov, priced_with_set, players, now=None, h12_used=False):
    """Per line: block reason or None. A REQUIRED item that is not verified blocks this market only.
    Player lines are also blocked when that player's figures are marked estimated/unverified."""
    req = requirements(group, h12_used)
    if not req or not prov:
        return None            # scans without provenance (before 2.6) are never blocked by this check
    for it in req["required"]:
        st, note = _item_state(it, prov, priced_with_set, now)
        if st != "verified":
            st = "unverified" if st == "unrecorded" else st
            return f"data: {it} {st}" + (f" - {note}" if note else "")
    if group.startswith("Player"):
        for pl in players or []:
            if (pl.get("estimated") or pl.get("status") == "unverified") and selection.startswith(pl.get("name", "\0") + " "):
                return f"data: player figures unverified - {pl.get('estimateBasis', 'estimate')}"
    return None


def coverage_report(groups_priced, prov, sets_by_group, sport="football", now=None, h12_used=False):
    """Coverage per market family from the items THAT family needs, plus an overall share.
    Families the model could not price because a required item is recorded missing are listed too
    (priced: false), so an absent market is visible rather than silently gone."""
    by, f_all, t_all = {}, 0, 0
    pref = "F" if sport == "football" else "H"
    unpriced = {g for g, r in DATA_REQUIREMENTS.items() if g not in groups_priced and r["required"][0].startswith(pref)
                and prov and any(_item_state(i, prov, False, now)[0] not in ("verified", "unrecorded") for i in r["required"])}
    for g in sorted(set(groups_priced) | unpriced):
        req = requirements(g, h12_used)
        if not req:
            continue
        items, found, missing = req["required"] + req["supporting"], 0, []
        for it in items:
            st, note = _item_state(it, prov, sets_by_group.get(g, False), now)
            if st == "verified":
                found += 1
            else:
                missing.append({"item": it, "status": st, "required": it in req["required"]})
        by[g] = {"priced": g in groups_priced, "required": req["required"], "supporting": req["supporting"], "found": found,
                 "total": len(items), "pct": round(100 * found / len(items)), "missing": missing}
        f_all += found
        t_all += len(items)
    items = {}
    for it in sorted({i for r in DATA_REQUIREMENTS.values() for i in r["required"] + r["supporting"]
                      if i != "price" and i[0] == pref} | {"F6" if pref == "F" else "H5"}
                     | ({"H6"} if h12_used else set())):
        items[it] = _norm_status(prov[it], now) if isinstance(prov.get(it), dict) else "unrecorded"
    return {"pct": round(100 * f_all / t_all) if t_all else None, "byMarket": by,
            "items": items, "recorded": bool(prov)}


def odds_age_minutes(odds_at, now):
    try:
        a = datetime.fromisoformat(str(odds_at).replace("Z", "+00:00"))
        b = datetime.fromisoformat(str(now).replace("Z", "+00:00"))
        return round((b - a).total_seconds() / 60)
    except Exception:
        return None


def hockey12_status(m, cfg, now):
    """(use 1.2?, reason when not). 1.2 is used only with its own inputs: an "h12" block from the data repo
    with the params this hockey12.py was chosen with, and provenance H6 that is verified and fresh."""
    if cfg.get("hockeyModel", "1.2") != "1.2":
        return False, "hockeyModel set to 1.1"
    if hockey12 is None:
        return False, "hockey12.py not available"
    b = m.get("h12")
    if not isinstance(b, dict):
        return False, "no h12 inputs"
    try:
        for side in ("home", "away"):
            for f in ("sf", "sa", "gf", "ga", "n"):
                float(b[side][f])
        if b.get("leagueCode", "nhl") not in hockey12.PARAMS_BY_LEAGUE:
            return False, f"h12 league {b.get('leagueCode')} has no 1.2 parameters"
        have = b.get("params") or {}
        want = hockey12.params_for(b)
        if any(k not in have for k in hockey12.STATE_KEYS) or \
                any(abs(float(have[k]) - float(v)) > 1e-9 for k, v in want.items() if k in have):
            return False, "h12 params differ from hockey12.py"
        # a block built before a pricing-only parameter was added is still valid: rates_from_block fills the
        # missing ones from hockey12.py, and the stored state does not depend on them
        if b.get("version", "").split(".")[0] != hockey12.VERSION.split(".")[0]:
            return False, "h12 version differs from hockey12.py"
    except Exception:
        return False, "h12 inputs incomplete"
    e = (m.get("provenance") or {}).get("H6")
    if not isinstance(e, dict):
        return False, "H6 provenance missing"
    st = _norm_status(e, now)
    if st != "verified":
        return False, f"H6 {st}"
    return True, None


def market_1x2(inp, mo):
    """De-margined home/away win probabilities from a complete public Match result set, else None."""
    hn, an = inp["home"].get("name", "Home"), inp["away"].get("name", "Away")
    ks = [line_key("Match result", hn), line_key("Match result", "Draw"), line_key("Match result", an)]
    o = [mo.get(k) for k in ks]
    if not all(isinstance(x, (int, float)) and x > 1 for x in o):
        return None
    ph, _, pa = novig(o)
    return {"ph": round(ph, 4), "pa": round(pa, 4), "source": "marketOdds Match result, de-margined"}


def process_match(m, statuses, now, cfg):
    sport = SPORT_KEY.get(str(m.get("sport", "football")).lower(), "football")
    inp = dict(m["inputs"])
    inp["sport"] = sport
    if sport == "football" and "market" not in inp:
        mk = market_1x2(inp, m.get("marketOdds") or {})
        if mk:
            inp["market"] = mk          # corners/cards v2 use who the market favours (computed here, never typed)
    priced = model.run(inp)
    h12_used, h12_info = False, None
    if sport == "hockey":
        h12_used, why_not = hockey12_status(m, cfg, now)
        if h12_used:
            lh, la = hockey12.rates_from_block(m["h12"])
            p12 = hockey12.price(lh, la, (inp["home"].get("name", "Home"), inp["away"].get("name", "Away")),
                                 dict(hockey12.params_for(m["h12"])), players=inp.get("players"))
            p12["markets"] = [x for x in p12["markets"] if 3 <= x["prob"] <= 97]
            p11 = priced                                  # 1.1 kept as a shadow on the same lines
            priced = {**p12, "modelVersion": "1.2-hockey", "expected": {"home_goals": round(lh, 2), "away_goals": round(la, 2)}}
            h12_info = {"used": "1.2", "league": m["h12"].get("leagueCode", "nhl"), "lam": [round(lh, 6), round(la, 6)], "expected11": p11["expected"],
                        "prob11": {line_key(x["group"], x["selection"]): x["prob"] for x in p11["markets"]},
                        "b2b": [bool(m["h12"].get("b2bHome")), bool(m["h12"].get("b2bAway"))],
                        "goalies": [(m["h12"].get("goalieHome") or {}).get("name"), (m["h12"].get("goalieAway") or {}).get("name")],
                        "stateBehind": bool(m["h12"].get("stateBehind"))}
        else:
            h12_info = {"used": "1.1", "fallbackReason": why_not}
    dq = data_quality(m.get("flags"))
    tier = data_tier(dq)
    mo_ref = m.get("marketOdds") or {}
    mgm = m.get("mgmLines") or {}
    books = m.get("bookOdds") or {}        # 3.13: {line key: {bookmaker: price}} from the Swedish odds feed
    pm = market_probs(priced["markets"], mo_ref)
    # 3.16 hockey grid anchor: fit the two goal rates to Pinnacle's moneyline and final totals, then price
    # every hockey line from them. Without it his bookmakers' own line - the final total, overtime
    # included - was never priced at all and the model's rates went out unchecked.
    hgrid = None
    if sport == "hockey" and cfg.get("marketAnchor"):
        hgn = (inp["home"].get("name", "Home"), inp["away"].get("name", "Away"))
        mlp = [pm.get(line_key("Moneyline (incl. OT)", x)) for x in hgn]
        htot = {}
        for x in priced["markets"]:
            t = re.match(r"Over (\d+(?:\.\d+)?)$", x["selection"]) if x["group"] == "Total goals" else None
            kk = line_key(x["group"], x["selection"])
            if t and kk in pm:
                htot[float(t.group(1))] = pm[kk]
        hg = cfg.get("hockeyGrid") or {}
        if hg.get("on", True) and all(isinstance(v, float) for v in mlp) and htot:
            infl = model.P["hockey_draw_inflation"]
            if h12_used and hockey12 is not None:
                infl = dict(hockey12.params_for(m["h12"])).get("draw_inflation", infl)
            fitted = fit_hockey_rates(mlp[0], mlp[1], htot, infl, model.P["hockey_ot_home_share"])
            if fitted and fitted[2] <= hg.get("maxResidual", 0.02) and hockey12 is not None:
                rep = hockey12.price(fitted[0], fitted[1], hgn, {"draw_inflation": infl},
                                     players=inp.get("players"))
                keep = {line_key(x["group"], x["selection"]) for x in priced["markets"]}
                priced = {**priced,
                          "markets": [x for x in rep["markets"]
                                      if line_key(x["group"], x["selection"]) in keep],
                          "expected": {"home_goals": round(fitted[0], 2), "away_goals": round(fitted[1], 2)}}
                pm = market_probs(priced["markets"], mo_ref)
                hgrid = {"lam": [round(fitted[0], 4), round(fitted[1], 4)],
                         "residual": round(fitted[2], 4), "lines": sorted(htot)}
    sources = m.get("flags", {}).get("priceSources", 0)
    lineup = m.get("flags", {}).get("lineup", "unknown")
    mins = _minutes_to(m.get("start"), now)
    sport_on = cfg["sports"].get(sport, "off") == "on"
    prov = m.get("provenance") or {}
    odds_at = m.get("oddsAt") or {}
    sets_by_group, key_group = {}, {}
    for x in priced["markets"]:
        kk = line_key(x["group"], x["selection"])
        key_group[kk] = x["group"]
        if kk in pm:
            sets_by_group[x["group"]] = True
    stale_min = cfg.get("staleOddsMin", 180)
    stale_keys = [kk for kk, t in odds_at.items() if (odds_age_minutes(t, now) or 0) > stale_min]
    # 3.10 grid anchor: fit the goal rates to Pinnacle's own 1X2 and totals, for the goal lines it does not quote
    mg, mgrid, mnames, grid_age = cfg.get("marketGrid") or {}, None, None, None
    if sport == "football" and cfg.get("marketAnchor") and mg.get("cv") is not None:
        hn0, an0 = inp["home"].get("name", "Home"), inp["away"].get("name", "Away")
        tri = [pm.get(line_key("Match result", x)) for x in (hn0, "Draw", an0)]
        tot = {}
        for x in priced["markets"]:
            t = re.match(r"Over (\d+(?:\.\d+)?)$", x["selection"]) if x["group"] == "Total goals" else None
            kk = line_key(x["group"], x["selection"])
            if t and kk in pm:
                tot[float(t.group(1))] = pm[kk]
        if all(isinstance(v, float) for v in tri) and tot:
            fitted = fit_market_grid(*tri, tot, mg["cv"], model.P["dc_rho"])
            if fitted and fitted[2] <= mg.get("maxResidual", 0.02):
                mgrid = fitted
                mnames = (hn0, an0)
                # 3.12: the age of the oldest price the grid was fitted to. Every line the grid prices is exactly
                # as old as those prices, so it must face the same staleness rule; without this a goal line
                # Pinnacle does not quote had no age at all and was posted on prices hours out of date (28 Nov
                # 2026, the morning scan: 20 picks on seven-hour-old Pinnacle numbers).
                ages = [odds_age_minutes(odds_at.get(kk), now)
                        for kk in [line_key("Match result", x) for x in (hn0, "Draw", an0)]
                        + [line_key("Total goals", f"Over {L:g}") for L in tot]
                        + [line_key("Total goals", f"Under {L:g}") for L in tot] if kk in odds_at]
                ages = [a for a in ages if a is not None]
                grid_age = max(ages) if ages else None
    grid_cache = {} if mgrid is None else {"g": mixed_grid(mgrid[0], mgrid[1], mg["cv"], model.P["dc_rho"])}
    # 3.10: the same grid fitted to the FIRST prices seen today, so a goal line Pinnacle does not quote still
    # knows which way the market has moved (research/line_drift_totals.json: on the over/under market the
    # movement is the whole signal - a soft price beating Pinnacle's fair price without it returned -5%)
    drift = m.get("drift") or {}
    if mgrid is not None and drift:
        tri0 = [(drift.get(line_key("Match result", x)) or {}).get("first") for x in mnames[:1] + ("Draw",) + mnames[1:]]
        tot0 = {L: (drift.get(line_key("Total goals", f"Over {L:g}")) or {}).get("first") for L in tot}
        tot0 = {L: v for L, v in tot0.items() if isinstance(v, float)}
        if all(isinstance(v, float) for v in tri0) and tot0:
            was = fit_market_grid(*tri0, tot0, mg["cv"], model.P["dc_rho"])
            if was and was[2] <= mg.get("maxResidual", 0.02):
                grid_cache["was"] = mixed_grid(was[0], was[1], mg["cv"], model.P["dc_rho"])
                seen = [e["since"] for e in drift.values() if e.get("since")]
                grid_cache["sinceWas"] = min(seen) if seen else None
    rows = []
    for x in priced["markets"]:
        k = line_key(x["group"], x["selection"])
        p = x["prob"] / 100
        s = prob_summary(p, tier, cfg)
        lo1, hi1 = v1_band(p, tier, cfg)
        status = statuses.get(x["group"], {}).get("status", "shadow")
        # The price he can actually bet at: one he typed, else the best his own bookmakers publish in the
        # Swedish odds feed (3.13), else the public reference, which is Pinnacle and NOT a price he can take.
        book, book_price = None, None
        for bk, pr in sorted((books.get(k) or {}).items()):
            if isinstance(pr, (int, float)) and pr > 1 and (book_price is None or pr > book_price):
                book, book_price = bk, pr
        odds = mgm.get(k) if isinstance(mgm.get(k), (int, float)) else book_price
        odds = odds if isinstance(odds, (int, float)) and odds > 1 else (
            odds if odds is not None else mo_ref.get(k))
        odds = odds if isinstance(odds, (int, float)) and odds > 1 else None
        # Gap check: de-margined set when complete; otherwise a single public price, de-margined
        # with an assumed 5% overround, so a one-sided price can no longer skip the check.
        ref1 = mo_ref.get(k)
        if k in pm:
            p_ref, ref_kind = pm[k], "novig"
        elif isinstance(ref1, (int, float)) and ref1 > 1:
            p_ref, ref_kind = 1 / ref1 / 1.05, "single"
        else:
            p_ref, ref_kind = None, None
        anchored = bool(cfg.get("marketAnchor")) and ref_kind == "novig"
        p_model = p
        row_tier = tier
        moved = None
        if not anchored and hgrid is not None and x["group"] in HOCKEY_GRID_FAMILIES:
            anchored, row_tier = "grid", "M"   # priced from the rates fitted to Pinnacle, not from the model
        if not anchored and mgrid is not None and x["group"] in GOAL_FAMILIES_ALL:
            pred = leg_predicate(x["group"], x["selection"], *mnames)
            if pred is not None:               # a goal line Pinnacle does not quote: the fitted market grid prices it
                p, anchored, row_tier = grid_prob(grid_cache["g"], [pred]), "grid", "M"
                if "was" in grid_cache:
                    moved = {"move": round((p - grid_prob(grid_cache["was"], [pred])) * 100, 1),
                             "since": grid_cache["sinceWas"], "kind": "grid"}
        if anchored is True and k in drift and drift[k].get("move") is not None:
            moved = {"move": round(drift[k]["move"] * 100, 1), "since": drift[k].get("since"), "kind": "price"}
        if anchored:
            if anchored is True:
                p = p_ref                      # minimum = 3% over Pinnacle's fair price (research/value_backtest.py)
            row_tier = "M"
            s = prob_summary(p, "M", cfg)
            lo1, hi1 = v1_band(p, "M", cfg)
        typed = (isinstance(mgm.get(k), (int, float)) and mgm.get(k) > 1) or book_price is not None
        gap = (p - p_ref) if p_ref is not None else None
        q, qb = quality_score(None if odds is None else ev(p, odds), status, tier, sources, gap, lineup, dq)
        # 3.11: on a market-priced line the market is moving toward, the required cushion drops (see driftEdge)
        de = cfg.get("driftEdge") or {}
        edged = bool(anchored) and moved is not None and de.get("edge") is not None \
            and moved["move"] >= 100 * de.get("min", 0.02)
        common = dict(cfg=cfg, status=status, tier=row_tier, odds=odds, gap=gap, quality=q,
                      minutes_to_start=mins, sport_on=sport_on, edge=de["edge"] if edged else None)
        ok1, why1, mo1 = evaluate_line(p, rules="v1", **common)
        ok2, why2, mo2 = evaluate_line(p, rules="v2", **common)
        block = data_check(x["group"], x["selection"], prov, sets_by_group.get(x["group"], False),
                           inp.get("players"), now, h12_used)
        if block:   # a market without its required facts is not posted; other markets are unaffected
            ok1, ok2, why1, why2 = False, False, why1 + [block], why2 + [block]
        if cfg.get("marketAnchor") and odds is not None and not typed:
            msg = "reference: Pinnacle's price only - worth it only if a bookmaker pays the minimum"
            ok1, ok2, why1, why2 = False, False, why1 + [msg], why2 + [msg]
        vo = cfg.get("verifiedOnly") or {}
        if vo.get("on"):                        # 3.14: a price he can actually take, or no offer at all
            msg = None
            if not typed:
                msg = "price: no price from his own bookmakers, so nothing to offer"
            elif odds is not None and odds < vo.get("minOdds", 1.2):
                msg = f"price: {odds} is below the {vo.get('minOdds', 1.2)} floor (no evidence that far down)"
            elif p > 0 and 1 / p > vo.get("maxFair", 6.0):
                msg = (f"price: fair {round(1 / p, 2)} is longer than {vo.get('maxFair', 6.0)} - the sharp "
                       f"price is thin that far out, so there is nothing to measure an edge against")
            elif p > 0 and odds is not None:
                fair = 1 / p
                need = next((o for cap, o in vo.get("bands") or [] if fair <= cap), None)
                if need is not None and odds < fair * (1 + need):
                    msg = (f"price: {odds} is only {round(100 * (odds / fair - 1), 1)}% over the fair {round(fair, 2)}; "
                           f"at that price {round(100 * need)}% is required (research/overlay_bands.json)")
            if msg:
                ok1, ok2, why1, why2 = False, False, why1 + [msg], why2 + [msg]
        age = odds_age_minutes(odds_at.get(k), now) if k in odds_at else None
        if age is None and anchored == "grid":
            age = grid_age                 # 3.12: as old as the prices the grid was fitted to
        stale_set = [kk for kk in stale_keys if key_group.get(kk) == x["group"] and kk in pm] if k in pm else []
        if (age is not None and age > stale_min) or stale_set:
            # a reference price older than staleOddsMin (own price or one in the set it is de-margined with)
            # never leads to a posted bet: the line is blocked; other lines are unaffected
            msg = (f"data: reference price stale ({age} min > {stale_min})" if age is not None and age > stale_min
                   else f"data: reference price set stale (another price in the set is older than {stale_min} min)")
            ok1, ok2, why1, why2 = False, False, why1 + [msg], why2 + [msg]
        active = cfg["mode"] == "active"
        rows.append({
            "group": x["group"], "selection": x["selection"], "key": k,
            "prob": round(p * 100, 1) if anchored else x["prob"], "fair": round(1 / p, 2) if anchored else x["fair"],
            "probLow": round((s["pLow"] if active else lo1) * 100, 1),
            "probHigh": round((s["pHigh"] if active else hi1) * 100, 1),
            "pQ": round(s["pQ"] * 100, 1), "nEff": s["nEff"],
            "minOdds": mo2 if active else mo1, "minOddsV1": mo1, "minOddsV2": mo2,
            "pMarket": None if gap is None else round(p_ref * 100, 1), "pMarketKind": ref_kind,
            "gap": None if gap is None else round(gap * 100, 1),
            "odds": odds, "ev": None if odds is None else round(ev(p, odds) * 100, 1),
            "status": status, "qualityScore": q, "qualityBreakdown": qb,
            "v1": {"post": ok1, "why": why1}, "v2": {"post": ok2, "why": why2},
            "oddsAgeMin": age,
            "oddsStale": None if age is None else age > stale_min,
        })
        if book_price is not None:         # 3.13: which of his bookmakers published this, and at what price
            rows[-1]["book"] = book
            rows[-1]["bookPrice"] = book_price
            rows[-1]["bookOdds"] = {bk: pr for bk, pr in (books.get(k) or {}).items()
                                    if isinstance(pr, (int, float)) and pr > 1}
        if anchored:
            rows[-1]["probModel"] = x["prob"]
            rows[-1]["anchored"] = anchored
        if moved is not None and abs(moved["move"]) >= 0.5:
            rows[-1]["drift"] = moved
        if edged:
            rows[-1]["driftEdged"] = True
        if h12_used:
            rows[-1]["prob11"] = h12_info["prob11"].get(k)
    # Shadow model 1.2: same inputs plus the P2 fields; stored next to 1.1, never used to decide.
    shadow12 = None
    if model12 is not None and sport == "football" and m.get("p2"):
        try:
            cands = model12.run_candidates(dict(inp, p2=m["p2"]))   # base, A, B on identical inputs
            for v, field in (("base", "prob12"), ("A", "prob12a"), ("B", "prob12b"), ("S", "prob12s"), ("H", "prob12h")):
                probs = {line_key(x["group"], x["selection"]): x["prob"] for x in cands[v]["markets"]}
                for r in rows:
                    if r["key"] in probs:
                        r[field] = probs[r["key"]]
            p12 = cands["base"]
            shadow12 = {"version": p12["modelVersion"], "detail": p12["p2detail"], "expected": p12["expected"],
                        "candidates": {v: {"detail": cands[v]["p2detail"], "expected": cands[v]["expected"]} for v in ("A", "B", "S", "H")}}
        except Exception as e:
            shadow12 = {"error": str(e)[:200]}
    out = {"id": m.get("id"), "event": m.get("event"), "sport": sport, "start": m.get("start"),
           "league": m.get("league"),      # the tonight profile prefers a league he follows on a near-tie
           "markets": rows, "expected": priced["expected"], "dataQuality": dq, "dataTier": tier,
           "modelVersion": priced["modelVersion"],
           "coverage": coverage_report({r["group"] for r in rows}, prov, sets_by_group, sport, now, h12_used),
           "decision": {"version": VERSION, "mode": cfg["mode"], "at": now,
                        "inputHash": input_hash({"inputs": m["inputs"], "flags": m.get("flags"),
                                                 "marketOdds": mo_ref, "mgmLines": mgm,
                                                 **({"h12": m["h12"]} if m.get("h12") else {})})}}
    if shadow12 is not None:
        out["model12"] = shadow12
    if m.get("drift"):
        out["drift"] = m["drift"]
    if h12_info is not None:
        out["hockeyModel"] = {k: v for k, v in h12_info.items() if k != "prob11"}
    if sport == "football":
        lh, la = football_lambdas(inp)
        out["grid"] = {"lh": round(lh, 6), "la": round(la, 6), "rho": model.P["dc_rho"], "cv": 0.0,
                       "home": inp["home"].get("name", "Home"), "away": inp["away"].get("name", "Away")}
        if mgrid is not None:                  # 3.10: builders and combos use the market's rates
            out["grid"].update(lh=round(mgrid[0], 6), la=round(mgrid[1], 6), cv=mg["cv"], source="market",
                               residual=round(mgrid[2], 5), modelLh=round(lh, 6), modelLa=round(la, 6))
            out["expected"] = dict(out["expected"], market_home_goals=round(mgrid[0], 2),
                                   market_away_goals=round(mgrid[1], 2))
    return out


# ---------------------------------------------------------------- products
def _tier_for(odds, p, e, cfg):
    """A label only, not a cap: every price that passes the value rules gets a tier.
    Long shots (odds >= 4) keep their extra value rule: edge >= 5%."""
    t = cfg["tiers"]
    if odds >= t["long"][0]:
        return "long" if e >= t["long"][2] else None
    if odds <= t["safe"][1] and p >= t["safe"][2]:
        return "safe"
    return "value"


FAMILY_GROUP = {**{g: "goals" for g in GOAL_FAMILIES_ALL}, "Corners": "corners", "Team corners": "corners",
                "Cards": "cards", "Red card": "cards", **{g: "hockey" for g in HOCKEY_TEAM}}
# Corners and cards are offered without a market price only when model.py priced them with the calibrated v2
# (research/corners_cards_v2.json; it needs the league block). The old 1.1 averages were no better than the league
# average on 24,000 matches, so 1.1 corners/cards are never offered unpriced.
CHECK_FAMILIES = ("Team goals", "Both teams to score", "Total goals",
                  "Player shots", "Player shots on target", "Player shots on goal", "Player points",
                  "Corners", "Team corners", "Cards")
SET_PIECE = {"Corners": "setPieceModel", "Team corners": "setPieceModel", "Cards": "cardsModel"}
PLAYER_FAMILIES = ("Player shots", "Player shots on target", "Player shots on goal")
COMBO_UNPRICED = ("Team goals", "Both teams to score", "Total goals", "Player shots", "Player shots on target",
                  "Player shots on goal", "Player points", "Corners", "Team corners", "Cards")


def _calibrated(m, r):
    """Unpriced corners/cards lines only from the calibrated v2 model."""
    f = SET_PIECE.get(r["group"])
    return f is None or str((m.get("expected") or {}).get(f, "")).startswith("v2")
_LINE = re.compile(r"(over|under) (\d+(?:\.\d+)?)$", re.I)


def _near(m, r, cfg):
    """3.6: an unpriced corners/cards line is used only when it lies within lineWindow of the expected count.
    3.9: and only within the range of lines bookmakers actually quote (offerLines)."""
    hr = cfg.get("hitrate") or {}
    win = (hr.get("lineWindow") or {}).get(r["group"])
    rng = (hr.get("offerLines") or {}).get(r["group"])
    if win is None and rng is None:
        return True
    mt = _LINE.search(r["selection"])
    exp = m.get("expected") or {}
    if not mt:
        return True
    line = float(mt.group(2))
    if rng and not rng[0] <= line <= rng[1]:
        return False
    if win is None:
        return True
    if r["group"] == "Corners":
        e = exp.get("corners")
    elif r["group"] == "Cards":
        e = exp.get("cards")
    else:   # Team corners: "<team> over x"
        g = m.get("grid") or {}
        e = exp.get("corners_home") if r["selection"].startswith(str(g.get("home", "\0")) + " ") else exp.get("corners_away")
    return not isinstance(e, (int, float)) or abs(line - e) <= win


_rank = lambda r: 0 if FAMILY_GROUP.get(r["group"]) in ("goals", "hockey") else 1 if r["group"].startswith("Player") else 2
GOAL_OVER = re.compile(r"(^Over )|( over )|(^Yes$)")


def _gkey(r):
    """Near-duplicate key: one market group per match, and every player market of one player counts as one
    (Oyarzabal 2+ shots and Oyarzabal 1+ on target are the same bet twice)."""
    if r["group"].startswith("Player"):
        return "player:" + r["selection"].rsplit(" ", 1)[0]
    return FAMILY_GROUP.get(r["group"], r["group"])


def _distrusted(m, cfg):
    """Family groups in which the model sits more than gapMax away from the market on some priced line:
    the model is not trusted for unpriced lines of that group in this match."""
    return {FAMILY_GROUP.get(r["group"], r["group"]) for r in m["markets"]
            if r.get("gap") is not None and abs(r["gap"]) / 100 > cfg["gapMax"]}


_ALLSHOTS = re.compile(r"(\d+)\+$")


def _offerable(r):
    """3.7 (owner, 27 Nov 2026): '1+ shots' (all shots, not on target) for a regular shooter is priced 1.02-1.08 at
    BetMGM, Bet365 and Svenska Spel, never near Jarvis' minimum: all-shots lines are used only from 2+."""
    if r["group"] == "Player shots":
        m = _ALLSHOTS.search(r["selection"])
        return bool(m) and int(m.group(1)) >= 2
    return True


def _checkable(r, rules, cfg=None):
    """An unpriced line that passes everything except the price check (and the quality score, which an unpriced
    line cannot reach because quality rewards a known price): market active/trial, sport on, starts late
    enough, its required data verified."""
    if ((cfg or {}).get("verifiedOnly") or {}).get("on"):
        return False            # 3.14: nothing is offered that he would have to go and price himself
    if r["odds"] is not None or r["status"] not in ("active", "trial") or not _offerable(r):
        return False
    return not [w for w in r[rules]["why"] if not w.startswith("quality")]


def _rows_of(b):
    """(matchId, line row) for every line a product holds."""
    if "line" in b:
        return [(b["matchId"], b["line"])]
    out = []
    for l in b.get("legs") or []:
        if isinstance(l, dict) and "line" in l:
            out.append((l["matchId"], l["line"]))
        elif isinstance(l, dict) and "group" in l:
            out.append((b.get("matchId"), l))
    return out


def _pick(r):
    return f'{r["selection"]} ({r["group"]})'


def _anchored_goals(m, cfg):
    """3.8: an anchored football match (Pinnacle's complete 1X2 set present): its goal markets are the market's,
    either directly (anchored true) or through the grid fitted to Pinnacle's prices (anchored "grid", 3.10)."""
    return bool(cfg.get("marketAnchor")) and m.get("sport") == "football" and any(
        r.get("anchored") and r["group"] == "Match result" for r in m["markets"])


def _leg(m, r):
    return {"matchId": m["id"], "event": m["event"], "start": m["start"], "pick": _pick(r), "line": r}


def extra_products(processed, cfg, rules, room, add, taken):
    """3.2 hit-rate extras: check-at-BetMGM singles, multi-match combos, same-match builders with a player leg."""
    hr = cfg["hitrate"]
    ck, cb, pb = hr["check"], hr["combo"], hr["playerBuilder"]
    trust = {m["id"]: _distrusted(m, cfg) for m in processed}
    ok_trust = lambda m, r: FAMILY_GROUP.get(r["group"], r["group"]) not in trust[m["id"]]
    # 3.10: a goal line of an anchored match may be offered again when the PRICE comes from the market - either
    # Pinnacle's own de-margined price or the grid fitted to it. Only a goal line still priced by the model is
    # kept out, because 3.8 established that the model's goal prices are worth nothing against the market.
    ok_group = lambda m, r: ok_trust(m, r) and not (r["group"] in GOAL_FAMILIES_ALL and _anchored_goals(m, cfg)
                                                    and not r.get("anchored"))
    # what the value singles and goal builders already hold (never offered twice)
    used_keys = set()
    for b in add.products:
        for mid, r in _rows_of(b):
            used_keys.add((mid, _gkey(r)))
    # check-the-price singles: the most likely line per match without a public price, in a sensible price range.
    # 3.10: run twice. First only lines whose probability comes from the MARKET (Pinnacle's own de-margined price
    # or the grid fitted to it) - over 1.5 goals, a team to score, both teams to score. They are the most widely
    # offered bets at his three bookmakers and the only check singles whose price rests on something measurable,
    # so they get the first slot of the match. Then the builders and combos below, then everything else.
    def check_pass(market_only):
        for m in processed:
            if not room(m["id"]):
                continue
            lines = [r for r in m["markets"] if r["group"] in CHECK_FAMILIES and _checkable(r, rules) and ok_group(m, r)
                     and _calibrated(m, r) and _near(m, r, cfg) and (r.get("anchored") or not market_only)
                     and r["prob"] / 100 >= ck["minProb"] and ck["minOdds"][0] <= r["minOdds"] <= ck["minOdds"][1]
                     and (m["id"], r["key"]) not in taken]
            seen = {k for mid, k in used_keys if mid == m["id"]}      # not again what another product already holds
            for r in sorted(lines, key=lambda r: -r["prob"]):
                grp = _gkey(r)
                if grp in seen:
                    continue
                seen.add(grp)
                if add({"tier": "safe" if r["prob"] >= 70 else "value", "kind": "check", "pick": _pick(r),
                        "matchId": m["id"], "event": m["event"], "start": m["start"], "needsPrice": True, "line": r},
                       [m["id"]]):
                    used_keys.add((m["id"], grp))

    check_pass(True)                      # market-priced goal lines take the first slot of each match


    # same-match builders (owner's favourite): a likely goal leg (over/yes) + a likely player-shots leg. Priced as independent legs:
    # both lean the same way (more attacking play), so the real joint chance is at least the product - cautious.
    for m in processed:
        if not room(m["id"]):
            continue
        goal = [r for r in m["markets"] if r["group"] in ("Total goals", "Team goals", "Both teams to score")
                and GOAL_OVER.search(r["selection"]) and r["prob"] / 100 >= pb["goalMinProb"] and ok_trust(m, r)
                and (r[rules]["post"] or _checkable(r, rules, cfg) or (r.get("gap") is not None and abs(r["gap"]) / 100 <= cfg["gapMax"]
                                                               and not [w for w in r[rules]["why"] if w.startswith(("data", "sport", "market", "starts"))]))
                and _offerable(r)]
        plays = [r for r in m["markets"] if r["group"] in PLAYER_FAMILIES and r["prob"] / 100 >= pb["playerMinProb"]
                 and _checkable(r, rules)]
        goal = [r for r in goal if (m["id"], _gkey(r)) not in used_keys]
        plays = [r for r in plays if (m["id"], _gkey(r)) not in used_keys]
        best = None
        for g in goal:
            for pl in plays:
                pj = g["prob"] / 100 * pl["prob"] / 100
                if pj < pb["minJoint"]:
                    continue
                Pj, mo = combo_min_odds([(g["prob"] / 100, g["nEff"]), (pl["prob"] / 100, pl["nEff"])], cfg, rules)
                if not (pb["odds"][0] <= mo <= pb["odds"][1]):
                    continue
                if best is None or Pj > best["confidence"] / 100:
                    best = {"tier": "builder", "kind": "playerBuilder", "matchId": m["id"], "event": m["event"], "start": m["start"],
                            "pick": f"{_pick(g)} + {_pick(pl)}",
                            "confidence": round(Pj * 100, 1), "minOdds": mo, "needsPrice": True, "legs": [g, pl]}
        if best and add(best, [m["id"]]):
            used_keys |= {(m["id"], _gkey(r)) for r in best["legs"]}
    # multi-match combos from what is left: one leg per match, the most likely legs
    cands = []
    for m in processed:
        best = None
        for r in m["markets"]:
            p = r["prob"] / 100
            if p < cb["legMinProb"] or r["minOdds"] < cb["legMinOdds"] or not ok_group(m, r) or (m["id"], r["key"]) in taken \
                    or (m["id"], _gkey(r)) in used_keys:
                continue
            # unpriced corners/cards are not calibrated yet: they may be single checks, never legs of a combo
            if not (r[rules]["post"] or (_checkable(r, rules, cfg) and r["group"] in COMBO_UNPRICED and _calibrated(m, r) and _near(m, r, cfg))):
                continue
            if best is None or (_rank(r), -r["prob"]) < (_rank(best), -best["prob"]):
                best = r
        if best:
            cands.append((m, best))
    cands.sort(key=lambda x: (_rank(x[1]), -x[1]["prob"]))
    used, n_combo = set(), 0
    while n_combo < cb.get("max", 99):
        legs, P = [], 1.0
        for m, r in cands:
            if m["id"] in used or not room(m["id"]) or len(legs) >= cb["maxLegs"]:
                continue
            if P * r["prob"] / 100 < cb["minJoint"]:
                continue
            legs.append((m, r))
            P *= r["prob"] / 100
        if len(legs) < 2:
            break
        Pj, mo = combo_min_odds([(r["prob"] / 100, r["nEff"]) for _, r in legs], cfg, rules)
        odds = math.prod(r["odds"] for _, r in legs) if all(r["odds"] for _, r in legs) else None
        bet = {"tier": "combo", "kind": "combo", "pick": " + ".join(_pick(r) for _, r in legs),
               "confidence": round(Pj * 100, 1), "minOdds": mo,
               "odds": None if odds is None else round(odds, 2), "needsPrice": odds is None,
               "start": min(m["start"] for m, _ in legs), "legs": [_leg(m, r) for m, r in legs]}
        used |= {m["id"] for m, _ in legs}        # each match in one combo at most, whatever happens below
        if odds is not None and odds < mo:
            continue
        if add(bet, [m["id"] for m, _ in legs]):
            used_keys |= {(m["id"], _gkey(r)) for m, r in legs}
            n_combo += 1
    check_pass(False)                     # then every other likely line without a public price
# ---------------------------------------------------------------- tonight's pick (3.15)
# The owner, 16 Dec 2026, after not opening Jarvis for twelve days: "above all we are going to rebuild what
# gets suggested, because this is deadly boring. We are trying to beat the market now... but I want to bet
# more like 'over 1.5 goals in Liverpool-Bournemouth tonight', 'over 3.5 yellow cards in Crystal Palace -
# Sunderland', a combo of the two. 'Gakpo 1+ shot on target + Sunderland win'. I want you to work out what is
# most likely to happen and suggest bets from that. As it is we are down to putting 10 kr on a draw every
# third day and it is never a draw. Right now I think it is completely useless. I do not use it at all."
#
# He is right that a Jarvis he never opens is worth nothing, so this picks ONE thing a day by how likely it
# is, not by whether it beats the market. What that costs is stated and never dressed up: a bookmaker margin
# makes these bets negative on average, and the honest number goes in the bet text. Two things are kept from
# the value rules: the price must beat the fair price by the same edge as everywhere else (minRatio), and
# the probability still comes from the market wherever Pinnacle prices it (3.8, 3.10), because an honest
# chance is the whole point of the exercise. One number on the card, and it is the one that pays.
# "Total goals (60 min)" is NOT here on purpose: Swedish bookmakers quote the hockey total for the whole
# game, overtime and the shootout included, so a 60-minute line is a bet he cannot place anywhere. It is
# still modelled and graded, for calibration. The 60-minute RESULT stays: BetMGM and Svenska Spel do quote
# the three-way regulation market.
TONIGHT_FAMILIES = ("Match result", "Double chance", "Total goals", "Both teams to score", "Team goals",
                    "Corners", "Team corners", "Cards", "Player shots", "Player shots on target",
                    "Moneyline (incl. OT)", "60-minute result")


def tonight_candidates(m, cfg, rules):
    """Lines on one match that could be tonight's pick, most likely first."""
    t = cfg.get("tonight") or {}
    out = []
    for r in m["markets"]:
        if r["group"] not in TONIGHT_FAMILIES or r["status"] not in ("active", "trial"):
            continue
        # Everything the value rules would refuse ON PRICE is allowed here; everything else still holds:
        # a market without its required data, a sport that is off, a match starting inside 30 minutes.
        if [w for w in r[rules]["why"] if w.startswith(("data", "sport", "market", "starts"))]:
            continue
        p = r["prob"] / 100
        if p <= 0:
            continue
        fair = 1 / p
        lo, hi = t.get("fairRange", [1.25, 3.00])
        if not lo <= fair <= hi:
            continue
        price = r.get("bookPrice") if isinstance(r.get("bookPrice"), (int, float)) else None
        if price is None:
            # No price from his own bookmakers: the market exists but the feed cannot reach it. Cards,
            # corners and player props are not offered for Swedish bookmakers at all, so for those he looks
            # the price up himself - one a day, which is the trade he accepted for picks worth having.
            if not t.get("allowUnpriced", True):
                continue
            ratio = None
        else:
            ratio = price / fair
            if ratio < t.get("minRatio", 1.03):
                continue
        out.append({"line": r, "prob": p, "fair": fair, "price": price, "ratio": ratio,
                    "needsPrice": price is None})
    return sorted(out, key=lambda c: -c["prob"])


def tonight_ladder(best, cfg, rules, skip=None):
    """Several matches, one leg each, multiplied together. None when it cannot be built honestly."""
    t = cfg.get("tonight") or {}
    L = t.get("ladder") or {}
    if not L.get("on", True):
        return None
    fams = set(L.get("families") or cfg.get("goalFamilies") or [])
    ratio = t.get("minRatio", 1.03)
    pool, seen = [], set()
    for m, c, legs in best:
        # legs: a same-match two-leg combo, which is not a ladder leg. One leg per match, the likeliest.
        if legs or m["id"] in seen or m["id"] == skip:
            continue
        line = c.get("line") or {}
        if line.get("group") not in fams or c["prob"] < L.get("legMinProb", 0.65):
            continue
        # 17 Dec 2026. A coupon's price is its legs' prices multiplied, and so is its fair price. So the
        # coupon beats its own fair price only if the legs do, on average: there is no arrangement of
        # fairly-or-worse priced legs that adds up to value. Picking legs by how LIKELY they are, as this
        # did, guarantees the opposite - each leg carries the bookmaker's 5 %, and five of them compound
        # to 28 %. Measured on his own screen that evening: Jarvis asked 3.36, Svenska Spel paid 2.40,
        # BetMGM 2.34, Bet365 2.46, and the five legs were each about 1.19 against a fair 1.25.
        # So a leg joins the ladder only on the same terms as the day's single: a real price, from one of
        # his own bookmakers, that already beats fair. Most evenings there will be no ladder at all.
        if not isinstance(c.get("ratio"), (int, float)) or c["ratio"] < ratio:
            continue
        seen.add(m["id"])
        pool.append((m, c))
    pool.sort(key=lambda x: -x[1]["prob"])
    chosen, joint = [], 1.0
    for m, c in pool:
        if len(chosen) >= L.get("maxLegs", 5):
            break
        j = joint * c["prob"]
        if j < L.get("minJoint", 0.30):
            break               # the pool is sorted, so every leg after this one is worse
        chosen.append((m, c))
        joint = j
    if len(chosen) < L.get("minLegs", 3):
        return None
    P, mo = combo_min_odds([(c["prob"], (c["line"].get("nEff") or 100)) for _, c in chosen], cfg, rules)
    prices = [c["price"] for _, c in chosen]
    books = sorted({c["line"].get("book") for _, c in chosen if c["line"].get("book")})
    out = {"kind": "ladder", "legs": [], "prob": round(P * 100, 1), "fairOdds": round(1 / P, 2),
           "minOdds": mo, "needsPrice": any(p is None for p in prices), "books": books}
    if all(isinstance(p, (int, float)) for p in prices):
        out["odds"] = round(math.prod(prices), 2)
        out["marginPct"] = round(100 * (1 - out["odds"] * P), 1)
    for m, c in chosen:
        out["legs"].append({"event": m["event"], "league": m.get("league"), "start": m["start"],
                            "what": _pick(c["line"]), "prob": round(c["prob"] * 100, 1),
                            "price": c["price"], "book": c["line"].get("book"),
                            "needsPrice": c["needsPrice"]})
    return out


def tonight_products(processed, cfg, rules, room, add, taken, now=None):
    """One pick for the day: the likeliest qualifying thing, singles and grid-priced goal combos together."""
    t = cfg.get("tonight") or {}
    lo, hi = t.get("fairRange", [1.25, 3.00])
    best = []
    for m in processed:
        if not room(m["id"]):
            continue
        # It is called tonight's pick, so it kicks off tonight: the board looks two days ahead and the first
        # version put a match 31 hours away on a widget that says "today".
        mins = _minutes_to(m.get("start"), now)
        if mins is not None and mins > 60 * t.get("withinHours", 18):
            continue
        cands = [c for c in tonight_candidates(m, cfg, rules) if (m["id"], c["line"]["key"]) not in taken]
        # EVERY candidate goes into the ranking, not the match's likeliest one: taking the top per match
        # first threw away a priced line further down the same match, which is exactly the one he can place
        # without looking anything up. perMatch is enforced after the ranking instead.
        for c in cands:
            best.append((m, c, None))
        # a two-leg goal combo from the same match, priced exactly off the score grid rather than multiplied
        g = m.get("grid")
        if g and t.get("combos", True):
            goals = [c for c in cands if c["line"]["group"] in cfg["goalFamilies"]][: t.get("comboPool", 4)]
            for i in range(len(goals)):
                for j in range(i + 1, len(goals)):
                    a, b = goals[i]["line"], goals[j]["line"]
                    if a["group"] == b["group"]:
                        continue
                    pj = joint_grid_prob(g["lh"], g["la"], [(a["group"], a["selection"]),
                                                            (b["group"], b["selection"])],
                                         g["home"], g["away"], g["rho"])
                    if pj is None or not (1 / hi <= pj <= 1 / lo) or pj < t.get("comboMinProb", 0.34):
                        continue
                    best.append((m, {"prob": pj, "fair": 1 / pj, "price": None, "ratio": None,
                                     "needsPrice": True, "line": None}, [goals[i], goals[j]]))
    # Fun first: the likeliest wins, but probabilities within `bucket` count as equal, and among those a
    # league he follows comes first, then the one he can place without looking any price up.
    pref = {lg: i for i, lg in enumerate(t.get("leagues") or [])}
    bucket = t.get("bucket", 0.02) or 1e-9

    def order(x):
        m, c = x[0], x[1]
        # A pick he can place without looking anything up is worth a few points of probability to him: he
        # asked twice for picks that need no price check, and cards, corners and player props have no
        # Swedish feed at all. So an unpriced pick must be clearly better, not marginally, to win.
        p = c["prob"] - (0 if not c["needsPrice"] else t.get("unpricedPenalty", 0.04))
        return (-int(p / bucket), pref.get(m.get("league"), len(pref)), -c["prob"])

    best.sort(key=order)
    picked, chosen = set(), []
    for x in best:
        if x[0]["id"] in picked and t.get("perMatch", 1) <= 1:
            continue
        picked.add(x[0]["id"])
        chosen.append(x)
        if len(chosen) >= t.get("perDay", 1):
            break
    # The runners-up, so the widget's larger sizes have something worth showing: the best candidate of each
    # other match tonight, in the same order the pick was chosen by. They are not bets and are never posted.
    shortlist, seen_m = [], set()
    for m, c, legs in best:
        if legs or m["id"] in seen_m or (chosen and m["id"] == chosen[0][0]["id"]):
            continue
        seen_m.add(m["id"])
        shortlist.append({"event": m["event"], "what": _pick(c["line"]),
                          "prob": round(c["prob"] * 100, 1), "start": m["start"],
                          "price": c["price"], "book": c["line"].get("book"),
                          "needsPrice": c["needsPrice"]})
        if len(shortlist) >= t.get("shortlist", 6):
            break
    for m, c, legs in chosen:
        fair = c["fair"]
        bet = {"kind": "tonight", "tier": "tonight", "matchId": m["id"], "event": m["event"],
               "league": m.get("league"), "start": m["start"], "confidence": round(c["prob"] * 100, 1),
               "fairOdds": round(fair, 2), "needsPrice": c["needsPrice"],
               "minOdds": ceil2(fair * t.get("minRatio", 1.03))}
        if legs:
            bet["pick"] = " + ".join(_pick(x["line"]) for x in legs)
            bet["legs"] = [x["line"] for x in legs]
        else:
            bet["pick"] = _pick(c["line"])
            bet["line"] = c["line"]
            if c["price"] is not None:
                bet.update({"odds": c["price"], "book": c["line"].get("book"),
                            "bookPrice": c["line"].get("bookPrice"),
                            "marginPct": round(100 * (1 - c["ratio"]), 1)})
        # Facts the widget can show beside the pick, so the card is not three lines on a colour: the two
        # sides, the market's own 1X2 split, and the goal rates the grid was fitted to. All of it is already
        # computed here; none of it is new modelling.
        exp = m.get("expected") or {}
        g = m.get("grid") or {}
        res = {r["selection"]: r["prob"] for r in m["markets"] if r["group"] == "Match result"}
        home, away = g.get("home"), g.get("away")
        bet["stats"] = {
            "home": home, "away": away,
            "xgHome": round(exp.get("home_goals"), 2) if isinstance(exp.get("home_goals"), (int, float)) else None,
            "xgAway": round(exp.get("away_goals"), 2) if isinstance(exp.get("away_goals"), (int, float)) else None,
            "pHome": res.get(home), "pDraw": res.get("Draw"), "pAway": res.get(away),
            "drift": ((c["line"] or {}).get("drift") or {}).get("move") if c.get("line") else None}
        bet["shortlist"] = shortlist
        bet["ladder"] = tonight_ladder(best, cfg, rules, skip=m["id"])
        add(bet, [m["id"]])


def build_products(processed, open_bets, cfg, rules, now=None):
    tonight = cfg.get("profile") == "tonight"
    hr = (cfg.get("hitrate") or {}) if cfg.get("profile") == "hitrate" else None
    per_event = {}
    for b in open_bets:
        if b.get("status") in ("pending", None) and not b.get("withdrawn"):
            for mid in [b.get("matchId")] + [l.get("matchId") for l in b.get("legs") or []]:
                if mid:
                    per_event[mid] = per_event.get(mid, 0) + 1
    taken = {(b.get("matchId"), b.get("key")) for b in open_bets}
    new, singles = [], []

    def room(mid):
        return cfg.get("maxPerEvent") is None or per_event.get(mid, 0) < cfg["maxPerEvent"]

    def add(bet, mids):
        if (cfg.get("maxNewPerRun") and len(new) >= cfg["maxNewPerRun"]) or not all(room(m) for m in mids):
            return False
        for m in mids:
            per_event[m] = per_event.get(m, 0) + 1
        new.append(bet)
        return True
    add.products = new          # extra_products reads what is already offered

    if tonight:                 # fun first: one likely pick, chosen without the value rules (3.15)
        tonight_products(processed, cfg, rules, room, add, taken, now)
        return new

    # singles: the best postable priced line per market group of each event (near-duplicates merged, no quota)
    for m in processed:
        cands = [r for r in m["markets"] if r[rules]["post"] and r["odds"] is not None
                 and (m["id"], r["key"]) not in taken
                 and (hr is None or r["prob"] / 100 >= hr.get("minProb", 0.60))]
        seen = set()
        for r in sorted(cands, key=lambda r: -r["ev"]):
            grp = _gkey(r)
            if grp in seen:
                continue
            t = _tier_for(r["odds"], r["prob"] / 100, r["ev"] / 100, cfg)
            if t and (hr is None or t in hr.get("tiers", ["safe", "value"])):
                singles.append((t, r, m))
                seen.add(grp)
    singles.sort(key=lambda x: -x[1]["ev"])
    for t, r, m in singles:  # no per-tier quotas: every single that passes the value rules
        add({"tier": t, "matchId": m["id"], "event": m["event"], "start": m["start"], "line": r}, [m["id"]])

    # acca: one leg per event, every leg value on its own and break-even at its cautious bound
    a = cfg["acca"]
    legs = []
    for m in processed:
        best = None
        for r in m["markets"]:
            o = r["odds"]
            if o is None or not (a["legOdds"][0] <= o <= a["legOdds"][1]) or r["status"] not in ("active", "trial"):
                continue
            blocked = [w for w in r[rules]["why"] if not w.startswith(("price", "quality", "trial"))]
            if blocked or ev(r["prob"] / 100, o) < a["legEv"]:
                continue
            if rules == "v2" and o < 1 / (r["pQ"] / 100):
                continue
            if best is None or r["ev"] > best[1]["ev"]:
                best = (m, r)
        if best and room(best[0]["id"]):
            legs.append(best)
    legs.sort(key=lambda x: -x[1]["ev"])
    chosen, total = [], 1.0
    for m, r in legs:
        if len(chosen) >= a["legs"][1] or total >= a["total"][0]:
            break
        chosen.append((m, r))
        total *= r["odds"]
    acca = None
    if hr is not None and not hr.get("acca", False):
        chosen = []
    if chosen and a["legs"][0] <= len(chosen) and a["total"][0] <= total <= a["total"][1]:
        P, mo = combo_min_odds([(r["prob"] / 100, r["nEff"]) for _, r in chosen], cfg, rules)
        if total >= mo:
            acca = {"tier": "acca", "odds": round(total, 2), "confidence": round(P * 100, 1), "minOdds": mo,
                    "start": min(m["start"] for m, _ in chosen),
                    "legs": [{"matchId": m["id"], "event": m["event"], "start": m["start"], "line": r} for m, r in chosen]}
            add(acca, [m["id"] for m, _ in chosen])

    # builder: exact goal-only combos, the best one per match, price to be checked at BetMGM
    for m in processed:
        builder = None
        g = m.get("grid")
        if not g or not room(m["id"]) or _anchored_goals(m, cfg):     # 3.8: no model-vs-market goal builders
            continue
        pool = [r for r in m["markets"] if r["group"] in cfg["goalFamilies"] and r["gap"] is not None
                and r["gap"] > (hr.get("builderLegGap", 0) if hr is not None else 0) and r["status"] in ("active", "trial")
                and not [w for w in r[rules]["why"] if w.startswith(("sport", "market", "starts", "model-market"))]]
        pool.sort(key=lambda r: -r["gap"])
        for i in range(len(pool)):
            for j in range(i + 1, len(pool)):
                if pool[i]["group"] == pool[j]["group"]:
                    continue
                pj = joint_grid_prob(g["lh"], g["la"], [(pool[i]["group"], pool[i]["selection"]),
                                                       (pool[j]["group"], pool[j]["selection"])], g["home"], g["away"], g["rho"])
                if not pj or not (cfg["builder"]["odds"][0] <= 1 / pj <= cfg["builder"]["odds"][1]):
                    continue
                if hr is not None and pj < hr.get("builderMinProb", 0.30):
                    continue
                n = min(pool[i]["nEff"], pool[j]["nEff"])
                pq = quantile(pj, n, cfg["quantile"])
                mo = ceil2((1 + cfg["edge"]) / pj) if rules == "v1" else ceil2(max((1 + cfg["edge"]) / pj, 1 / pq))
                score = pool[i]["gap"] + pool[j]["gap"]
                if builder is None or score > builder["_score"]:
                    builder = {"tier": "builder", "matchId": m["id"], "event": m["event"], "start": m["start"],
                               "confidence": round(pj * 100, 1), "minOdds": mo, "needsPrice": True, "_score": score,
                               "legs": [pool[i], pool[j]]}
        if builder:
            builder.pop("_score")
            add(builder, [builder["matchId"]])
    if hr is not None and hr.get("extras"):
        extra_products(processed, cfg, rules, room, add, taken)
    flag_shared_matches(new)
    return new


def _mids(b):
    return {x for x in [b.get("matchId")] + [l.get("matchId") for l in b.get("legs") or [] if isinstance(l, dict)] if x}


def flag_shared_matches(products):
    """No cap per match (owner); instead every product says which other products of this run depend on the same
    match (sharedWith: indexes in the product list), so their outcomes are related."""
    ms = [_mids(b) for b in products]
    for i, b in enumerate(products):
        sh = [j for j in range(len(products)) if j != i and ms[i] & ms[j]]
        if sh:
            b["sharedWith"] = sh


# ---------------------------------------------------------------- run / verify
def run(payload, cfg=None):
    cfg = cfg or load_config(payload.get("config"))
    now = payload["now"]
    statuses = payload.get("markets", {})
    processed = [process_match(m, statuses, now, cfg) for m in payload["matches"]]
    open_bets = payload.get("openBets", [])
    active = "v2" if cfg["mode"] == "active" else "v1"
    shadow = "v1" if active == "v2" else "v2"
    return {"decisionVersion": VERSION, "mode": cfg["mode"], "rules": active, "now": now,
            "matches": [storable(m) for m in processed],
            "profile": cfg.get("profile", "value"),
            "products": build_products(processed, open_bets, cfg, active, now),
            "shadowProducts": build_products(processed, open_bets, cfg, shadow, now),
            # what the other product profile would have posted with the active rules (recorded, never posted)
            "otherProfileProducts": build_products(processed, open_bets,
                                                   dict(cfg, profile="value" if cfg.get("profile") == "hitrate" else "hitrate"), active, now),
            "favourites": favourites(processed, cfg, active),
            "hunts": hunts(processed, cfg),
            "summary": summarise(processed), "coverage": run_coverage(processed)}


def hunts(processed, cfg):
    """3.9 price hunt. Two findings decided this list (research/line_drift.json, 24,581 matches):
      * a soft bookmaker simply paying more than Pinnacle's fair price is a weak signal: closing-line value +1.5%
      * the same bet, but only where Pinnacle's own de-margined price has moved toward the pick by at least 2 points,
        gave 260 bets, +26.2% return and closing-line value +18.5%, positive in all four complete seasons
    So Jarvis hunts with the movement, never against it. Caveat kept in mind: the backtest saw the whole
    opening-to-closing move, while a scan only sees the part of it that has happened so far.
    These are not bets until one of his bookmakers pays the price - he types the odds himself."""
    hc = cfg.get("hunt") or {}
    lo, hi = hc.get("fair", [3.0, 8.0])
    dmin = hc.get("driftMin", 0.02)
    groups = hc.get("groups", ["Match result", "Moneyline (incl. OT)"])
    out = []
    for m in processed:
        drift = m.get("drift") or {}
        for r in m["markets"]:
            if not r.get("anchored") or r["group"] not in groups or not r.get("odds") or r["status"] not in ("active", "trial"):
                continue
            if not lo <= 100 / r["prob"] <= hi:
                continue
            if [w for w in r["v1"]["why"] if w.startswith(("sport", "starts", "data", "market"))]:
                continue
            d = drift.get(r["key"])
            if not d or d["move"] < dmin:
                continue
            out.append({"matchId": m["id"], "event": m["event"], "start": m["start"], "pick": _pick(r), "key": r["key"],
                        "prob": r["prob"], "fair": round(100 / r["prob"], 2),
                        # the hunt keeps asking for fair or better: the relaxed minimum of 3.11 is for a price he
                        # has already found, not for a target to aim at (537 bets at fair-or-better: CLV +13.3%)
                        "minOdds": ceil2((1 + cfg["edge"]) * 100 / r["prob"]),
                        "pinnacle": r["odds"], "move": round(d["move"] * 100, 1), "since": d["since"],
                        "wasProb": round(d["first"] * 100, 1)})
    out.sort(key=lambda h: -h["move"])
    out = out[: hc.get("max", 24)]
    out.sort(key=lambda h: h["start"] or "")
    return out


def favourites(processed, cfg, rules):
    """3.6: the most likely result/goal line of each match (one per match), for the strong-favourites list.
    Only lines with their data verified, active/trial, and not more than gapMax away from the market."""
    fc = cfg.get("favourites") or {}
    out = []
    for m in processed:
        best = None
        for r in m["markets"]:
            if r["group"] not in fc.get("groups", []) or r["prob"] / 100 < fc.get("minProb", 0.72):
                continue
            if r["status"] not in ("active", "trial") or [w for w in r[rules]["why"] if w.startswith(("data", "sport", "starts", "market"))]:
                continue
            if r.get("gap") is not None and abs(r["gap"]) / 100 > cfg["gapMax"]:
                continue
            if r["prob"] / 100 > fc.get("maxProb", 0.87):      # 1.07 shots such as over 0.5 goals are no use to anyone
                continue
            # prefer the plainest bet: a match result when one qualifies, otherwise the most likely line
            score = (r["group"] != "Match result", -r["prob"])
            if best is None or score < best[0]:
                best = (score, r)
        if best:
            r = best[1]
            out.append({"matchId": m["id"], "event": m["event"], "start": m["start"], "pick": _pick(r), "key": r["key"],
                        "prob": r["prob"], "fair": round(100 / r["prob"], 2), "minOdds": r["minOdds"], "pMarket": r.get("pMarket"), "odds": r["odds"],
                        "value": bool(r[rules]["post"])})
    out.sort(key=lambda x: -x["prob"])
    return out[:fc.get("max", 12)]


def run_coverage(processed):
    """Run-level view for the log: mean coverage, matches at 100%, weakest matches, blocked lines."""
    rec = [m for m in processed if (m.get("coverage") or {}).get("recorded") and m["coverage"]["pct"] is not None]
    weak = sorted(rec, key=lambda m: m["coverage"]["pct"])[:5]
    return {"matchesRecorded": len(rec), "avgPct": round(sum(m["coverage"]["pct"] for m in rec) / len(rec)) if rec else None,
            "matchesFull": sum(m["coverage"]["pct"] == 100 for m in rec),
            "blockedLines": sum(any(w.startswith("data:") for w in r["v1"]["why"]) for m in processed for r in m["markets"]),
            "weakest": [f'{m.get("event")}: ' + ", ".join(sorted({f'{x["item"]} ({x["status"]})'
                         for g in m["coverage"]["byMarket"].values() for x in g["missing"]})) for m in weak if m["coverage"]["pct"] < 100],
            "itemSuccess": item_success(rec)}


def item_success(matches):
    """How often each data point was delivered verified: {item: {verified, total, pct, byStatus}}."""
    out = {}
    for m in matches:
        for it, st in (m["coverage"].get("items") or {}).items():
            d = out.setdefault(it, {"verified": 0, "total": 0, "byStatus": {}})
            d["total"] += 1
            d["verified"] += st == "verified"
            d["byStatus"][st] = d["byStatus"].get(st, 0) + 1
    for d in out.values():
        d["pct"] = round(100 * d["verified"] / d["total"]) if d["total"] else None
    return out


def summarise(processed):
    s = {"lines": 0, "v1Post": 0, "v2Post": 0, "both": 0, "v1Only": 0, "v2Only": 0, "priced": 0}
    for m in processed:
        for r in m["markets"]:
            s["lines"] += 1
            if r["odds"] is None:        # unpriced lines wait for the BetMGM check
                continue
            s["priced"] += 1
            a, b = r["v1"]["post"], r["v2"]["post"]
            s["v1Post"] += a
            s["v2Post"] += b
            s["both"] += a and b
            s["v1Only"] += a and not b
            s["v2Only"] += b and not a
    return s


def storable(match):
    """Compact copy of a processed match for the database (no per-line quality breakdown;
    reasons kept only for priced lines)."""
    m = dict(match)
    rows = []
    for r in match["markets"]:
        r = {k: v for k, v in r.items() if k not in ("qualityBreakdown", "fair") and v is not None}
        if "odds" not in r:
            r["v1"] = {"post": r["v1"]["post"]}
            r["v2"] = {"post": r["v2"]["post"]}
        rows.append(r)
    m["markets"] = rows
    return m


def verify(payload, stored, cfg=None, tol=0.051):
    """Re-run the stored inputs and compare the stored numbers. Any difference larger than
    rounding means a probability or minimum was changed outside the pipeline."""
    res = run(payload, cfg)
    issues = []
    fresh = {m["id"]: {r["key"]: r for r in m["markets"]} for m in res["matches"]}
    for mid, lines in stored.items():
        for k, r in lines.items():
            f = fresh.get(mid, {}).get(k)
            if f is None:
                issues.append(f"{mid} {k}: not produced by the pipeline")
                continue
            for fld in ("prob", "minOdds"):
                if fld in r and abs(float(r[fld]) - float(f[fld])) > tol:
                    issues.append(f"{mid} {k}: stored {fld} {r[fld]} vs pipeline {f[fld]}")
    return issues


# ---------------------------------------------------------------- closing line value
def clv(odds_taken, close_prices, minutes_before, cfg):
    """close_prices: the reference market's full outcome set at the snapshot, selection first.
    Returns (clv, label). Only snapshots within closeMinutes of kick-off count as 'close'."""
    if not close_prices or odds_taken is None:
        return None, "none"
    p_close = novig(close_prices)[0] if len(close_prices) > 1 else 1 / close_prices[0]
    label = "close" if minutes_before is not None and 0 <= minutes_before <= cfg["closeMinutes"] else "pre-close"
    if len(close_prices) == 1:
        label += "-with-margin"
    return round(odds_taken * p_close - 1, 4), label


# ---------------------------------------------------------------- shadow evaluation
def _ll(p, y):
    p = min(max(p, 1e-6), 1 - 1e-6)
    return -(y * math.log(p) + (1 - y) * math.log(1 - p))


def match_counts(graded):
    """Distinct matches per market family (lines in one match are correlated)."""
    fam = {}
    for g in graded:
        fam.setdefault(g["group"], set()).add(g["matchId"])
    return {k: len(v) for k, v in fam.items()}


def evaluate(graded, weights=(0.0, 0.25, 0.5, 0.75, 1.0)):
    """graded: [{matchId, at, group, pModel, pMarket (or None), y in {0,1}}].
    Model-only, market-only and blends p = w*model + (1-w)*market, scored per match.
    w is chosen on the earlier half of matches and tested on the later half."""
    both = [g for g in graded if g.get("pMarket") is not None and g.get("pMarketKind", "novig") == "novig"
            and g["y"] in (0, 1)]
    mids = sorted({g["matchId"] for g in both}, key=lambda m: min(x["at"] for x in both if x["matchId"] == m))
    half = set(mids[: len(mids) // 2])
    train = [g for g in both if g["matchId"] in half]
    test = [g for g in both if g["matchId"] not in half]

    def score(rows, w):
        if not rows:
            return None
        per = {}
        for g in rows:
            p = w * g["pModel"] + (1 - w) * g["pMarket"]
            per.setdefault(g["matchId"], []).append(_ll(p, g["y"]))
        return sum(sum(v) / len(v) for v in per.values()) / len(per)

    best_w = min(weights, key=lambda w: score(train, w) if train else 0) if train else None
    return {"matches": len(mids), "lines": len(both), "trainMatches": len(half), "testMatches": len(mids) - len(half),
            "logLossByWeight": {str(w): score(both, w) for w in weights},
            "chosenWeight": best_w,
            "test": {"model": score(test, 1.0), "market": score(test, 0.0),
                     "blend": score(test, best_w) if best_w is not None else None},
            "calibration": calibration([g for g in graded if g["y"] in (0, 1)]),
            "familyMatches": match_counts(graded),
            "enough": len(mids) >= 30}


def compare_all(graded, models=("p12", "p12a", "p12b", "p12s", "p12h"), min_matches=200, min_cross=50):
    """Every shadow model against 1.1 and the market, on the lines where ALL of them exist
    (identical matches for every comparison). Returns {model: compare_models block}."""
    rows = [g for g in graded if all(g.get(k) is not None for k in models)]
    return {k: compare_models([dict(g, p12=g[k]) for g in rows], min_matches, min_cross) for k in models}


def compare_models(graded, min_matches=200, min_cross=50):
    """Shadow evaluation of model 1.2 against 1.1 and the no-vig market.
    graded: [{matchId, at, group, cross (bool), p11, p12, pMarket (or None), pMarketKind, y in {0,1}}].
    Lines are averaged within each match first (they are correlated), then matches are compared in
    pairs. Returns mean log-loss differences with 95% intervals overall, cross-league, domestic and
    per market family. Promotion is never automatic: 'thresholdMet' only says the owner may review."""
    rows = [g for g in graded if g.get("p12") is not None and g.get("p11") is not None and g["y"] in (0, 1)]

    def per_match(sub, with_market=False):
        acc = {}
        for g in sub:
            if with_market and (g.get("pMarket") is None or g.get("pMarketKind", "novig") != "novig"):
                continue
            a = acc.setdefault(g["matchId"], [0.0, 0.0, 0.0, 0])
            a[0] += _ll(g["p11"], g["y"]); a[1] += _ll(g["p12"], g["y"])
            a[2] += _ll(g["pMarket"], g["y"]) if with_market else 0.0
            a[3] += 1
        return [(v[0] / v[3], v[1] / v[3], v[2] / v[3]) for v in acc.values()]

    def ci(d):
        n = len(d)
        if n < 2:
            return {"n": n, "mean": (d[0] if d else None), "lo95": None, "hi95": None}
        mu = sum(d) / n
        sd = math.sqrt(sum((x - mu) ** 2 for x in d) / (n - 1))
        return {"n": n, "mean": mu, "lo95": mu - 1.96 * sd / math.sqrt(n), "hi95": mu + 1.96 * sd / math.sqrt(n)}

    def block(sub):
        pm = per_match(sub)
        pmk = per_match(sub, with_market=True)
        return {"matches": len(pm), "m12_minus_m11": ci([b - a for a, b, _ in pm]),
                "m12_minus_market": ci([b - c for _, b, c in pmk]), "m11_minus_market": ci([a - c for a, _, c in pmk])}

    fams = sorted({g["group"] for g in rows})
    res = {"all": block(rows), "cross": block([g for g in rows if g.get("cross")]),
           "domestic": block([g for g in rows if not g.get("cross")]),
           "byFamily": {f: block([g for g in rows if g["group"] == f]) for f in fams}}
    res["thresholdMet"] = res["all"]["matches"] >= min_matches and res["cross"]["matches"] >= min_cross
    return res


def calibration(graded, bins=(0, 0.2, 0.4, 0.6, 0.8, 1.0001)):
    out = []
    for lo, hi in zip(bins, bins[1:]):
        rows = [g for g in graded if lo <= g["pModel"] < hi]
        if rows:
            out.append({"bin": f"{lo:.1f}-{min(hi, 1):.1f}", "n": len(rows),
                        "predicted": round(sum(g["pModel"] for g in rows) / len(rows), 3),
                        "observed": round(sum(g["y"] for g in rows) / len(rows), 3)})
    return out


def interval_coverage(graded, cfg):
    """Rough check that the q10-q90 interval is honest: in each probability bin the observed
    hit rate should fall inside the average interval about 80% of the time across bins.
    Needs a few hundred graded lines; until then intervalCalibrated stays False."""
    rows = [g for g in graded if g.get("pLow") is not None and g["y"] in (0, 1)]
    cal = []
    for lo, hi in zip((0, 0.2, 0.4, 0.6, 0.8), (0.2, 0.4, 0.6, 0.8, 1.0001)):
        b = [g for g in rows if lo <= g["pModel"] < hi]
        if len(b) >= 30:
            obs = sum(g["y"] for g in b) / len(b)
            low = sum(g["pLow"] for g in b) / len(b)
            high = sum(g["pHigh"] for g in b) / len(b)
            cal.append({"bin": f"{lo:.1f}-{min(hi, 1):.1f}", "n": len(b), "observed": round(obs, 3),
                        "low": round(low, 3), "high": round(high, 3), "inside": low <= obs <= high})
    return {"bins": cal, "ready": len(cal) >= 3}


# ---------------------------------------------------------------- CLI
def _main():
    cmd, path = sys.argv[1], sys.argv[2]
    data = json.load(open(path))
    if cmd == "run":
        print(json.dumps(run(data), ensure_ascii=False, indent=1))
    elif cmd == "verify":
        print(json.dumps({"issues": verify(data, data["stored"])}, ensure_ascii=False, indent=1))
    elif cmd == "slip":
        cfg = load_config(data.get("config"))
        print(json.dumps(price_slip(data["legs"], data.get("grids", {}), cfg), ensure_ascii=False, indent=1))
    elif cmd == "evaluate":
        print(json.dumps(evaluate(data["graded"]), ensure_ascii=False, indent=1))
    else:
        raise SystemExit(f"unknown command {cmd}")


def price_slip(legs, grids, cfg):
    """legs: [{matchId, group, selection, prob (%), nEff}], grids: {matchId: grid}. Same-match legs
    are priced exactly from the grid when all are goal markets; otherwise the slip is shadow."""
    rules = "v2" if cfg["mode"] == "active" else "v1"
    by = {}
    for l in legs:
        by.setdefault(l["matchId"], []).append(l)
    parts = []
    for mid, ls in by.items():
        if len(ls) == 1:
            parts.append((ls[0]["prob"] / 100, ls[0].get("nEff", cfg["nEff"]["C"])))
            continue
        g = grids.get(mid)
        pj = None
        if g and all(l["group"] in cfg["goalFamilies"] for l in ls):
            pj = joint_grid_prob(g["lh"], g["la"], [(l["group"], l["selection"]) for l in ls], g["home"], g["away"], g["rho"])
        if pj is None:
            return {"shadow": True, "reason": "same-match legs outside goal markets need a joint model"}
        parts.append((pj, min(l.get("nEff", cfg["nEff"]["C"]) for l in ls)))
    P, mo = combo_min_odds(parts, cfg, rules)
    return {"shadow": False, "prob": round(P * 100, 2), "minOdds": mo, "rules": rules}


if __name__ == "__main__":
    _main()
