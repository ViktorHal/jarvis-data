"""3.16: hockey priced the way his bookmakers quote it.

16 Dec 2026, the first ladder Jarvis ever built was three NHL "over" lines. Two things were wrong with it
and both were invisible until someone looked at Pinnacle's own screen:

  * Jarvis priced "Total goals (60 min)". Swedish bookmakers quote the hockey total for the whole game,
    overtime and the shootout included. The price he would have found belonged to a different bet.
  * Nothing read Pinnacle's hockey totals at all - the only hockey price the feed took was the moneyline -
    so the model's goal rates went out unchecked. On Anaheim - Vancouver it had 4.74 + 2.99 = 7.7 goals
    where Pinnacle's own prices implied about 6.8, and over 5.5 came out at 78% instead of about 67%.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "jarvis"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fetch"))
import decision as D  # noqa: E402
import model  # noqa: E402

NOW = "2026-12-16T18:00:00Z"
CFG = D.load_config({"marketAnchor": True})
INFL = model.P["hockey_draw_inflation"]
SHARE = model.P["hockey_ot_home_share"]


class TheFinalTotalIsAThingNow(unittest.TestCase):
    def test_the_model_prices_the_total_his_bookmakers_quote(self):
        out, _ = model.hockey({"home": {"name": "A", "gf": 3.2, "ga": 3.0},
                               "away": {"name": "B", "gf": 3.0, "ga": 3.2}})
        groups = {x["group"] for x in out}
        self.assertIn("Total goals", groups)          # whole game, overtime included
        self.assertIn("Total goals (60 min)", groups)  # kept for grading and calibration

    def test_the_final_total_is_never_less_likely_to_go_over_than_the_60_minute_one(self):
        # A tie after sixty minutes adds exactly one more goal, so the final total can only be higher.
        out, _ = model.hockey({"home": {"name": "A", "gf": 3.2, "ga": 3.0},
                               "away": {"name": "B", "gf": 3.0, "ga": 3.2}})
        p = {(x["group"], x["selection"]): x["prob"] for x in out}
        for line in ("Over 4.5", "Over 5.5", "Over 6.5"):
            self.assertGreaterEqual(p[("Total goals", line)], p[("Total goals (60 min)", line)], line)

    def test_over_and_under_still_add_up(self):
        out, _ = model.hockey({"home": {"name": "A", "gf": 3.4, "ga": 2.8},
                               "away": {"name": "B", "gf": 2.6, "ga": 3.3}})
        p = {(x["group"], x["selection"]): x["prob"] for x in out}
        for line in (4.5, 5.5, 6.5, 7.5, 8.5):
            self.assertAlmostEqual(p[("Total goals", f"Over {line}")] + p[("Total goals", f"Under {line}")],
                                   100, places=4)


class TheFit(unittest.TestCase):
    def rates(self, lh, la):
        return D._hockey_probs(lh, la, INFL)

    def test_it_finds_back_the_rates_it_was_given(self):
        lh, la = 3.4, 2.9
        ph, pd, pa, tot = self.rates(lh, la)
        totals = {L: sum(v for k, v in tot.items() if k > L) for L in (5.5, 6.5, 7.5)}
        got = D.fit_hockey_rates(ph + pd * SHARE, pa + pd * (1 - SHARE), totals, INFL, SHARE)
        self.assertIsNotNone(got)
        self.assertAlmostEqual(got[0], lh, places=1)
        self.assertAlmostEqual(got[1], la, places=1)
        self.assertLess(got[2], 0.01)

    def test_no_totals_means_no_fit(self):
        self.assertIsNone(D.fit_hockey_rates(0.6, 0.4, {}, INFL, SHARE))

    def test_a_missing_moneyline_means_no_fit(self):
        self.assertIsNone(D.fit_hockey_rates(None, 0.4, {5.5: 0.6}, INFL, SHARE))

    def test_the_fitted_total_beats_a_hot_model_on_a_lopsided_match(self):
        # Anaheim (3.84 for) against Vancouver (4.39 against) is exactly the shape that makes the model
        # run hot. Pinnacle said about 6.8 goals; the model said 7.7.
        exp = model.hockey({"home": {"name": "A", "gf": 3.843, "ga": 3.736},
                            "away": {"name": "B", "gf": 2.306, "ga": 4.395}})[1]
        self.assertGreater(exp["home_goals"] + exp["away_goals"], 7.0)
        ph, pd, pa, tot = self.rates(3.6, 3.2)       # a market-shaped 6.8-goal game
        totals = {L: sum(v for k, v in tot.items() if k > L) for L in (6.5, 7.5)}
        got = D.fit_hockey_rates(ph + pd * SHARE, pa + pd * (1 - SHARE), totals, INFL, SHARE)
        self.assertLess(got[0] + got[1], 7.0)


class WhatTheRunDoes(unittest.TestCase):
    def match(self, pinnacle=True):
        m = {"id": "nhl1", "event": "Anaheim Ducks - Vancouver Canucks", "sport": "hockey", "league": "NHL",
             "start": "2026-12-17T02:00:00Z",
             "inputs": {"home": {"name": "Anaheim Ducks", "gf": 3.843, "ga": 3.736},
                        "away": {"name": "Vancouver Canucks", "gf": 2.306, "ga": 4.395}},
             "flags": {"priceSources": 2, "primarySource": True}}
        if pinnacle:
            m["marketOdds"] = {
                D.line_key("Moneyline (incl. OT)", "Anaheim Ducks"): 1.3922,
                D.line_key("Moneyline (incl. OT)", "Vancouver Canucks"): 3.23,
                D.line_key("Total goals", "Over 6.5"): 1.7042,
                D.line_key("Total goals", "Under 6.5"): 2.21,
                D.line_key("Total goals", "Over 7.5"): 2.63,
                D.line_key("Total goals", "Under 7.5"): 1.5181}
            m["oddsAt"] = {k: NOW for k in m["marketOdds"]}
        return m

    def rows(self, m):
        st = {g: {"status": "active"} for g in D.TONIGHT_FAMILIES + ("Total goals (60 min)", "Puck line")}
        out = D.process_match(m, st, NOW, CFG)
        return out, {(r["group"], r["selection"]): r for r in out["markets"]}

    def test_the_goal_rates_come_down_to_the_market(self):
        out, _ = self.rows(self.match())
        exp = out["expected"]
        self.assertLess(exp["home_goals"] + exp["away_goals"], 7.2)

    def test_every_hockey_goal_line_is_marked_as_coming_from_the_market(self):
        _, rows = self.rows(self.match())
        r = rows[("Total goals", "Over 5.5")]
        self.assertIn(r.get("anchored"), (True, "grid"))

    def test_without_pinnacle_totals_nothing_is_anchored_and_the_model_stands(self):
        out, rows = self.rows(self.match(pinnacle=False))
        self.assertFalse(rows[("Total goals", "Over 5.5")].get("anchored"))
        self.assertGreater(out["expected"]["home_goals"] + out["expected"]["away_goals"], 7.0)

    def test_a_60_minute_total_is_never_offered_as_tonight_s_bet(self):
        # He cannot place it at any bookmaker he has.
        self.assertNotIn("Total goals (60 min)", D.TONIGHT_FAMILIES)
        self.assertNotIn("Total goals (60 min)", CFG["tonight"]["ladder"]["families"])

    def test_the_60_minute_result_is_still_offered(self):
        # BetMGM and Svenska Spel do quote the three-way regulation market.
        self.assertIn("60-minute result", D.TONIGHT_FAMILIES)


if __name__ == "__main__":
    unittest.main()
