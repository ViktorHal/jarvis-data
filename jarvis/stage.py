"""When a pick becomes a final call (owner, 26 Nov 2026): a pick found early is PRELIMINARY; it becomes FINAL ("play
now") in the last scheduled scan before its kick-off, when most news is known. Player picks additionally wait for
the official line-up (the hourly kick-off check confirms the player starts).

A VERIFIED PRICE IS NEVER HELD (4 Dec 2026). Waiting was right while a pick was a suggestion he still had to
price himself: more news, same price to look up. It is wrong once the pick IS a price, because the price is the
whole bet and it decays. research/early_vs_late.json, on identical matches: a soft bookmaker's OPENING price
beat the sharp fair price by 3% on 8,316 lines and returned +5.82%, while the same bookmaker's CLOSING price
did so on 916 lines and returned +0.11% - nine times fewer chances and no measurable edge. It had already cost
him: on 2 Dec Jarvis posted St Johnstone at Svenska Spel 2.10 against a fair 1.96, held it as preliminary, and
withdrew it at 20:10 because the price had fallen to 1.94. The pick was right; the waiting destroyed it.

So pass verified=True for a pick that carries a bookmaker price (decision.py 3.14 posts no other kind) and it
is final at once. finalAt is still returned, for the record of when the last look would have been.

usage: python3 jarvis/stage.py <start ISO UTC> [<now ISO UTC>] [--verified]
       -> {"finalAt": ISO UTC, "stage": "final" | "preliminary"}
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

STO = ZoneInfo("Europe/Stockholm")
SCANS = ((7, 44), (11, 44), (13, 44), (17, 44), (20, 10))     # Stockholm time, the scheduled scans
MIN_BEFORE = timedelta(minutes=30)                            # decision.py never posts inside 30 minutes


def _dt(s):
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def final_call(start):
    """The last scan at least 30 minutes before kick-off (looking back up to two days)."""
    st = _dt(start)
    local = st.astimezone(STO)
    best = None
    for back in range(0, 3):
        day = (local - timedelta(days=back)).date()
        for h, m in SCANS:
            s = datetime(day.year, day.month, day.day, h, m, tzinfo=STO)
            if s + MIN_BEFORE <= st and (best is None or s > best):
                best = s
        if best:
            break
    return best.astimezone(timezone.utc)


def stage_for(start, now, verified=False):
    """'final' from the pick's final-call scan on (5 minutes' grace), else 'preliminary'.

    verified: the pick already carries a price from one of his own bookmakers, so it is placed now and there
    is nothing left to wait for. See the note at the top of this file.
    """
    fc = final_call(start)
    if verified:
        return "final", fc
    n = _dt(now)
    return ("final" if n >= fc - timedelta(minutes=5) else "preliminary"), fc


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    st = args[0]
    now = args[1] if len(args) > 1 else datetime.now(timezone.utc).isoformat()
    s, fc = stage_for(st, now, verified="--verified" in sys.argv)
    print(json.dumps({"finalAt": fc.strftime("%Y-%m-%dT%H:%M:%SZ"), "stage": s}))
