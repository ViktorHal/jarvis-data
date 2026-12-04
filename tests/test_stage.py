"""A verified price is never held (jarvis/stage.py, 4 Dec 2026).

Waiting for the last scan before kick-off was right while a pick was a suggestion he had to price himself.
It is wrong once the pick IS a price: on 2 Dec Jarvis posted St Johnstone at Svenska Spel 2.10 against a
fair 1.96, held it as preliminary, and withdrew it at 20:10 because the price had fallen to 1.94.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "jarvis"))
import stage as S  # noqa: E402

KICKOFF = "2026-12-06T19:45:00Z"


class Staging(unittest.TestCase):
    def test_an_unverified_pick_found_early_still_waits(self):
        s, fc = S.stage_for(KICKOFF, "2026-12-04T11:00:00Z")
        self.assertEqual(s, "preliminary")
        self.assertEqual(fc.strftime("%Y-%m-%dT%H:%M:%SZ"), "2026-12-06T19:10:00Z")

    def test_a_verified_pick_is_final_at_once_however_early(self):
        for now in ("2026-12-04T11:00:00Z", "2026-12-05T23:59:00Z", "2026-12-06T19:00:00Z"):
            s, fc = S.stage_for(KICKOFF, now, verified=True)
            self.assertEqual(s, "final", now)
            self.assertEqual(fc.strftime("%Y-%m-%dT%H:%M:%SZ"), "2026-12-06T19:10:00Z",
                             "finalAt is still reported, for the record of when the last look would have been")

    def test_the_last_scan_before_kickoff_is_still_a_final_call_without_the_flag(self):
        s, _ = S.stage_for(KICKOFF, "2026-12-06T19:11:00Z")
        self.assertEqual(s, "final")

    def test_the_final_call_is_at_least_thirty_minutes_before_kick_off(self):
        import datetime
        for ko in ("2026-12-06T19:45:00Z", "2026-12-06T12:00:00Z", "2026-12-07T06:30:00Z"):
            fc = S.final_call(ko)
            st = datetime.datetime.fromisoformat(ko.replace("Z", "+00:00"))
            self.assertGreaterEqual((st - fc).total_seconds(), 30 * 60, ko)


if __name__ == "__main__":
    unittest.main()
