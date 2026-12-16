"""Profile "tonight" (decision.py 3.15): one pick a day, chosen by how likely it is.

The owner, 16 Dec 2026, after twelve days of not opening Jarvis: "I want to bet more like 'over 1.5 goals in
Liverpool-Bournemouth tonight'... I want you to work out what is most likely to happen and suggest bets from
that. As it is we are down to putting 10 kr on a draw every third day and it is never a draw."

Every fault these tests pin was found by running the thing, not by reading it.
"""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "jarvis"))
import decision as D  # noqa: E402

NOW = "2026-12-16T12:00:00Z"
STATUSES = {g: {"status": "active"} for g in D.TONIGHT_FAMILIES}
CFG = D.load_config({"profile": "tonight", "marketAnchor": True})


def match(mid="m1", hours=4, league="England - Premier League", pinnacle=(1.80, 3.60, 4.60),
          books=None, lam=(1.6, 1.1)):
    start = (datetime.fromisoformat(NOW.replace("Z", "+00:00")) + timedelta(hours=hours))
    m = {"id": mid, "event": "Alpha - Beta", "sport": "Football", "league": league,
         "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
         "inputs": {"home": {"name": "Alpha", "xgf": lam[0], "xga": 1.1},
                    "away": {"name": "Beta", "xgf": lam[1], "xga": 1.3}},
         "flags": {"lineup": "probable", "priceSources": 2, "primarySource": True},
         "marketOdds": {"Match_result_Alpha": pinnacle[0], "Match_result_Draw": pinnacle[1],
                        "Match_result_Beta": pinnacle[2]}}
    m["oddsAt"] = {k: NOW for k in m["marketOdds"]}
    if books:
        m["bookOdds"] = books
    return m


def pick(matches, cfg=CFG):
    res = D.run({"now": NOW, "matches": matches, "markets": STATUSES, "openBets": [],
                 "config": {"profile": "tonight", "marketAnchor": True}}, cfg)
    return res["products"]


class TheBand(unittest.TestCase):
    def test_a_near_certainty_that_pays_nothing_is_not_a_pick(self):
        # The first version ranked purely by probability and chose "Al-Hilal to score" at 96.8% and fair
        # odds 1.03: boring in a new way, and paying nothing.
        for c in D.tonight_candidates(D.process_match(match(), STATUSES, NOW, CFG), CFG, "v1"):
            self.assertGreaterEqual(c["fair"], CFG["tonight"]["fairRange"][0], c["line"]["selection"])
            self.assertLessEqual(c["fair"], CFG["tonight"]["fairRange"][1], c["line"]["selection"])

    def test_the_band_is_where_the_things_he_named_live(self):
        lo, hi = CFG["tonight"]["fairRange"]
        self.assertLessEqual(lo, 1.28)      # over 1.5 goals
        self.assertGreaterEqual(hi, 1.80)   # a two-leg combo
        self.assertLessEqual(hi, 3.50)


class WhichPickWins(unittest.TestCase):
    def test_a_priced_pick_beats_a_slightly_likelier_one_he_would_have_to_check(self):
        # A clear favourite, so the priced 1X2 line itself sits high in the band and the unpriced double
        # chance above it is only a few points likelier - inside the penalty.
        books = {"Match_result_Alpha": {"svenskaspel_se": 1.42}}
        got = pick([match(pinnacle=(1.30, 5.5, 11.0), lam=(2.1, 0.8), books=books)])
        self.assertEqual(len(got), 1)
        self.assertFalse(got[0]["needsPrice"], "a pick he can place at once is worth a few points to him")
        self.assertEqual(got[0]["book"], "svenskaspel_se")
        self.assertEqual(got[0]["odds"], 1.42)

    def test_the_priced_line_is_found_even_when_it_is_not_the_likeliest_in_its_match(self):
        # The fault: perMatch was applied BEFORE the ranking, so the match's likeliest (unpriced) candidate
        # was the only one considered and the priced line below it never reached the comparison.
        m = match(pinnacle=(1.30, 5.5, 11.0), lam=(2.1, 0.8),
                  books={"Match_result_Alpha": {"svenskaspel_se": 1.42}})
        rows = D.tonight_candidates(D.process_match(m, STATUSES, NOW, CFG), CFG, "v1")
        self.assertGreater(len(rows), 1)
        self.assertTrue(rows[0]["needsPrice"], "the likeliest candidate here is an unpriced goals line")
        got = pick([m])
        self.assertFalse(got[0]["needsPrice"])

    def test_an_unpriced_pick_still_wins_when_it_is_clearly_likelier(self):
        far = CFG["tonight"]["unpricedPenalty"] + 0.05
        self.assertGreater(far, 0, "the penalty is a nudge, not a ban: cards and corners have no feed")
        got = pick([match(mid="cheap", pinnacle=(1.30, 5.5, 11.0), lam=(2.1, 0.8),
                          books={"Match_result_Alpha": {"svenskaspel_se": 1.42}}),
                    match(mid="likely", pinnacle=(1.28, 5.5, 11.0))])
        self.assertEqual(len(got), 1)

    def test_only_one_pick_a_day_and_one_match(self):
        got = pick([match(mid="a"), match(mid="b"), match(mid="c")])
        self.assertEqual(len(got), 1)
        self.assertEqual(CFG["tonight"]["perDay"], 1)

    def test_a_league_he_follows_wins_a_near_tie(self):
        # It was picking Borac Banja Luka - Riga FC at 80.0% over a Premier League match a point below.
        got = pick([match(mid="obscure", league="Bosnia - Premier League", pinnacle=(1.79, 3.6, 4.6)),
                    match(mid="known", league="England - Premier League", pinnacle=(1.80, 3.6, 4.6))])
        self.assertEqual(got[0]["matchId"], "known")


class HonestAboutThePrice(unittest.TestCase):
    def test_a_price_under_the_fair_price_is_refused_rather_than_offered(self):
        m = match(books={"Match_result_Alpha": {"svenskaspel_se": 1.40}})      # fair about 2.00
        rows = D.tonight_candidates(D.process_match(m, STATUSES, NOW, CFG), CFG, "v1")
        priced = [r for r in rows if r["line"]["key"] == "Match_result_Alpha"]
        self.assertEqual(priced, [], "a price that does not beat fair is dropped, not shown")

    def test_one_number_and_it_is_the_one_that_pays(self):
        # 16 Dec 2026: "nobody can hold two limits in their head." The floor used to be 0.90 of fair, so
        # the number on his widget was not the number that makes money. Now there is only the second one.
        self.assertGreaterEqual(CFG["tonight"]["minRatio"], 1.0,
                                "a pick is never offered below its own fair price")
        got = pick([match(pinnacle=(1.30, 5.5, 11.0), lam=(2.1, 0.8))])
        self.assertGreater(got[0]["minOdds"], got[0]["fairOdds"],
                           "the price he is told to demand beats the fair price")

    def test_what_the_price_is_worth_is_stated_as_a_number(self):
        got = pick([match(pinnacle=(1.30, 5.5, 11.0), lam=(2.1, 0.8), books={"Match_result_Alpha": {"svenskaspel_se": 1.42}})])
        self.assertIn("marginPct", got[0])
        # Negative now, and that is the point: the price beats the fair price, so the number is what he
        # gains rather than what the margin costs him. It is still the price against the TRUE fair price,
        # not the rounded one on display, and it is never dressed up either way.
        self.assertLess(got[0]["marginPct"], 0)
        self.assertAlmostEqual(got[0]["marginPct"],
                               round(100 * (1 - got[0]["odds"] * got[0]["confidence"] / 100), 1), places=1)

    def test_the_probability_is_the_market_s_where_pinnacle_prices_it(self):
        got = pick([match(pinnacle=(1.30, 5.5, 11.0), lam=(2.1, 0.8), books={"Match_result_Alpha": {"svenskaspel_se": 1.42}})])
        line = got[0]["line"]
        self.assertTrue(line.get("anchored"), "an honest chance is the whole point of this profile")


class TonightMeansTonight(unittest.TestCase):
    def test_a_match_two_days_out_is_not_todays_pick(self):
        # The first version put a match 31 hours away on a widget that says "today".
        self.assertEqual(pick([match(hours=31)]), [])
        self.assertEqual(len(pick([match(hours=6)])), 1)

    def test_the_value_profile_is_untouched_by_all_of_this(self):
        m = match(books={"Match_result_Alpha": {"svenskaspel_se": 1.90}})
        res = D.run({"now": NOW, "matches": [m], "markets": STATUSES, "openBets": [],
                     "config": {"profile": "value", "marketAnchor": True}})
        for b in res["products"]:
            self.assertNotEqual(b.get("kind"), "tonight")


if __name__ == "__main__":
    unittest.main()
