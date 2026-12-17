"""The ladder: one leg on each of several matches tonight, multiplied together.

The owner, 16 Dec 2026: "I want it to hold different kinds of bet. Sometimes, when many matches are on at
once, they should be bet builders... but the important thing is that we keep the idea that it should be
reasonable to win. I follow someone on Twitter who posts '8 CL matches: 4 of them over 2.5, 3 over 1.5 and
one BTTS'. That gives fairly high odds and sometimes it comes in."

So: several matches, one leg each, high-probability goal lines, and a floor on the joint probability that
keeps it at about one win in four rather than a lottery ticket.
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "jarvis"))
import decision as D  # noqa: E402

NOW = "2026-12-16T12:00:00Z"
CFG = D.load_config({"profile": "tonight", "marketAnchor": True})
L = CFG["tonight"]["ladder"]


def leg(mid, prob, group="Total goals", selection="Over 1.5", price="ok", n=400, start_h=4):
    """price "ok" is a real bookmaker price that beats fair by 5 %; None is a line with no price at all."""
    start = datetime.fromisoformat(NOW.replace("Z", "+00:00")) + timedelta(hours=start_h)
    m = {"id": mid, "event": "Alpha %s - Beta %s" % (mid, mid), "league": "England - Premier League",
         "start": start.strftime("%Y-%m-%dT%H:%M:%SZ")}
    if price == "ok":
        price = round(1 / prob * 1.05, 2)
    line = {"group": group, "selection": selection, "nEff": n, "book": "betmgm_se" if price else None,
            "bookPrice": price}
    c = {"line": line, "prob": prob, "fair": 1 / prob, "price": price,
         "ratio": (price / (1 / prob)) if price else None, "needsPrice": price is None}
    return (m, c, None)


def best(*legs):
    return list(legs)


class ItBuilds(unittest.TestCase):
    def test_three_likely_legs_on_three_matches_make_a_ladder(self):
        out = D.tonight_ladder(best(leg("a", 0.78), leg("b", 0.78), leg("c", 0.69)), CFG, "v1")
        self.assertIsNotNone(out)
        self.assertEqual(len(out["legs"]), 3)
        self.assertAlmostEqual(out["prob"], round(0.78 * 0.78 * 0.69 * 100, 1), places=1)
        self.assertEqual(out["fairOdds"], round(1 / (0.78 * 0.78 * 0.69), 2))

    def test_the_legs_are_on_different_matches(self):
        out = D.tonight_ladder(best(leg("a", 0.78), leg("a", 0.77, selection="Over 2.5"),
                                    leg("b", 0.76), leg("c", 0.75)), CFG, "v1")
        self.assertEqual(len({l["event"] for l in out["legs"]}), len(out["legs"]))

    def test_the_match_of_the_single_pick_is_left_out(self):
        # Otherwise the same evening carries the same match twice, in two bets, which is one exposure
        # wearing two hats.
        out = D.tonight_ladder(best(leg("a", 0.79), leg("b", 0.78), leg("c", 0.77), leg("d", 0.76)),
                               CFG, "v1", skip="a")
        self.assertTrue(all("a" not in l["event"].split() for l in out["legs"]))
        self.assertEqual(len(out["legs"]), 3)


class OnlyLegsThatBeatTheirOwnPrice(unittest.TestCase):
    """17 Dec 2026. A coupon's price is its legs' prices multiplied, and so is its fair price, so the
    coupon beats fair only if its legs do. Built from the LIKELIEST legs instead, it asked 3.36 and the
    three bookmakers paid 2.40, 2.34 and 2.46: the 5 % margin on each of five legs compounds to 28 %."""

    def test_a_leg_with_no_price_is_never_taken(self):
        self.assertIsNone(D.tonight_ladder(best(leg("a", 0.78, price=None), leg("b", 0.78, price=None),
                                                leg("c", 0.77, price=None)), CFG, "v1"))

    def test_a_leg_priced_at_fair_is_never_taken(self):
        legs = [leg(c, 0.78, price=round(1 / 0.78, 2)) for c in "abc"]
        self.assertIsNone(D.tonight_ladder(best(*legs), CFG, "v1"))

    def test_a_leg_just_under_the_edge_is_never_taken(self):
        r = CFG["tonight"]["minRatio"]
        legs = [leg(c, 0.78, price=round(1 / 0.78 * (r - 0.01), 3)) for c in "abc"]
        self.assertIsNone(D.tonight_ladder(best(*legs), CFG, "v1"))

    def test_the_coupon_then_beats_its_own_fair_price(self):
        out = D.tonight_ladder(best(leg("a", 0.78), leg("b", 0.78), leg("c", 0.69)), CFG, "v1")
        self.assertGreater(out["odds"], out["fairOdds"],
                           "legs that each beat fair multiply into a coupon that beats fair")

    def test_a_ladder_never_needs_a_price_checked_by_hand(self):
        out = D.tonight_ladder(best(leg("a", 0.78), leg("b", 0.78), leg("c", 0.69)), CFG, "v1")
        self.assertFalse(out["needsPrice"])
        self.assertTrue(all(not l["needsPrice"] for l in out["legs"]))


class ItStaysHonest(unittest.TestCase):
    def test_fewer_than_minLegs_is_no_ladder_at_all(self):
        self.assertIsNone(D.tonight_ladder(best(leg("a", 0.78), leg("b", 0.78)), CFG, "v1"))

    def test_a_leg_below_the_probability_floor_is_not_taken(self):
        out = D.tonight_ladder(best(leg("a", 0.78), leg("b", 0.78), leg("c", 0.74),
                                    leg("d", L["legMinProb"] - 0.02)), CFG, "v1")
        self.assertEqual(len(out["legs"]), 3)

    def test_it_stops_before_the_joint_probability_falls_through_the_floor(self):
        out = D.tonight_ladder(best(*[leg(c, 0.70) for c in "abcdefgh"]), CFG, "v1")
        self.assertGreaterEqual(out["prob"] / 100, L["minJoint"])

    def test_never_more_legs_than_maxLegs(self):
        out = D.tonight_ladder(best(*[leg(c, 0.95) for c in "abcdefgh"]), CFG, "v1")
        self.assertLessEqual(len(out["legs"]), L["maxLegs"])

    def test_about_one_win_in_four_at_worst(self):
        # "Reasonable to win" is the whole point. A floor below 1 in 5 is a lottery ticket.
        self.assertGreaterEqual(L["minJoint"], 0.20)
        self.assertLessEqual(L["minJoint"], 0.45)

    def test_a_same_match_two_leg_combo_is_not_a_ladder_leg(self):
        m, c, _ = leg("a", 0.78)
        combo = (m, c, ["two", "legs"])
        out = D.tonight_ladder([combo, leg("b", 0.78), leg("c", 0.77), leg("d", 0.76)], CFG, "v1")
        self.assertTrue(all("a" not in l["event"].split() for l in out["legs"]))

    def test_only_the_families_that_are_calibrated(self):
        # Cards, corners and player shots have no Swedish price feed and no market baseline, so they are
        # single checks at most, never multiplied into a four-leg price.
        for bad in ("Cards", "Corners", "Player shots"):
            self.assertNotIn(bad, L["families"], bad)
        out = D.tonight_ladder(best(leg("a", 0.9, group="Cards", selection="Over 3.5"),
                                    leg("b", 0.78), leg("c", 0.77), leg("d", 0.76)), CFG, "v1")
        self.assertTrue(all(l["what"].startswith("Over 1.5") for l in out["legs"]))


class WhatItReports(unittest.TestCase):
    def test_a_priced_ladder_reports_the_price_and_what_it_is_worth(self):
        out = D.tonight_ladder(best(leg("a", 0.78, price=1.35), leg("b", 0.78, price=1.35),
                                    leg("c", 0.69, price=1.55)), CFG, "v1")
        self.assertFalse(out["needsPrice"])
        self.assertEqual(out["odds"], round(1.35 * 1.35 * 1.55, 2))
        self.assertEqual(out["books"], ["betmgm_se"])
        self.assertLess(out["marginPct"], 0, "every leg beat fair, so the coupon does too")

    def test_one_unpriced_leg_takes_that_leg_out_rather_than_the_ladder(self):
        out = D.tonight_ladder(best(leg("a", 0.78), leg("b", 0.78), leg("c", 0.69),
                                    leg("d", 0.77, price=None)), CFG, "v1")
        self.assertEqual(len(out["legs"]), 3)
        self.assertFalse(out["needsPrice"])

    def test_every_leg_carries_what_to_bet_and_how_likely_it_is(self):
        out = D.tonight_ladder(best(leg("a", 0.78), leg("b", 0.78), leg("c", 0.69)), CFG, "v1")
        for l in out["legs"]:
            self.assertTrue(l["event"] and l["what"] and l["start"])
            self.assertGreater(l["prob"], 0)

    def test_the_price_to_demand_is_never_below_the_fair_price(self):
        # Four uncertain legs multiplied compound their error, so the ladder asks for a cushion rather than
        # the 90% of fair a single is allowed.
        out = D.tonight_ladder(best(leg("a", 0.78), leg("b", 0.78), leg("c", 0.69)), CFG, "v1")
        self.assertGreaterEqual(out["minOdds"], out["fairOdds"])


class ItCanBeTurnedOff(unittest.TestCase):
    def test_off_means_none(self):
        cfg = D.load_config({"profile": "tonight", "marketAnchor": True})
        cfg["tonight"] = dict(cfg["tonight"], ladder=dict(L, on=False))
        self.assertIsNone(D.tonight_ladder(best(leg("a", 0.78), leg("b", 0.78), leg("c", 0.77)), cfg, "v1"))


if __name__ == "__main__":
    unittest.main()
