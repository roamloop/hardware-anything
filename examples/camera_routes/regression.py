"""Run from the source checkout with Python 3.11+. All inputs are synthetic."""

import json
import sys
from copy import deepcopy
from pathlib import Path

folder = Path(__file__).resolve().parent
sys.path.insert(0, str(folder))
from check import check, MAX_AGE_MS, ROLES

src = folder.parents[1] / "src"
if (src / "hardware_anything/drivers/base.py").is_file():
    sys.path.insert(0, str(src))
    from hardware_anything.drivers.base import FreshnessMonitor
else:
    FreshnessMonitor = None  # Standalone copy without the source tree.


def fixtures():
    swapped = json.loads((folder / "swapped.json").read_text(encoding="utf-8"))
    good = deepcopy(swapped)
    good["top"], good["wrist"] = good["wrist"], good["top"]
    yield "swapped", swapped, "FAIL", "reversed_response_order"
    yield "normal", good, "PASS", "matched_this_window"

    still = deepcopy(good)
    for role in ROLES:
        for row in still[role]:
            if row[1] > 100:
                row[1:] = still[role][0][1:]  # identical quiet samples
    yield "static at rest", still, "PASS", "matched_this_window"
    back = deepcopy(swapped)
    back["plan"].reverse()
    yield "wrist first", back, "PASS", "matched_this_window"
    edge = deepcopy(good)
    edge["top"][0][0] = 1000 - MAX_AGE_MS
    yield "age at limit", edge, "PASS", "matched_this_window"

    for name, i, ts, reason in [
        ("one ms stale", 0, 1000 - MAX_AGE_MS - 1, "stale_top"),
        ("clock reversed", 1, 800, "invalid_clock_top"),
        ("cached time", 1, 990, "invalid_clock_top"),
        ("future time", 1, 2001, "invalid_clock_top"),
    ]:
        trace = deepcopy(good)
        trace["top"][i][0] = ts
        yield name, trace, "FAIL", reason
    dark = deepcopy(good)
    dark["wrist"][1][1] = dark["top"][3][1] = 10
    yield "both respond", dark, "UNKNOWN", "no_unique_response"
    quiet = deepcopy(still)
    for role in ROLES:
        for row in quiet[role]:
            row[1:] = quiet[role][0][1:]
    yield "no response", quiet, "UNKNOWN", "no_unique_response"
    missing = deepcopy(good)
    missing["wrist"] = []
    yield "no wrist frames", missing, "UNKNOWN", "missing_wrist"


def baseline(trace, static):
    if FreshnessMonitor is None or not all(trace[r] for r in ROLES):
        return "-"
    for role in ROLES:
        monitor = FreshnessMonitor(max_age_ms=MAX_AGE_MS)
        for now, (ts, _, tag) in zip(trace["checks_ms"], trace[role], strict=True):
            # Encoded labels stand in for equal or unequal payloads. No media.
            if not monitor.evaluate(str(tag).encode(), ts, now, allow_static_scene=static).fresh:
                return "hold"
    return "ok"


def main():
    print("Synthetic case     Age    Hash   Static  Route    Reason")
    for name, trace, status, reason in fixtures():
        report = check(trace)
        if (report["status"], report["reason"], report["may_actuate"]) != (status, reason, False):
            raise AssertionError((name, report))
        fresh = all(len(trace[r]) == 5 and all(0 <= now - row[0] <= MAX_AGE_MS
                    for now, row in zip(trace["checks_ms"], trace[r])) for r in ROLES)
        age = "ok" if fresh else "hold"
        print(f"{name:18} {age:6} {baseline(trace, False):6} {baseline(trace, True):7} {status:8} {reason}")
    print("All expected outcomes reproduced. No motion is authorized.")


if __name__ == "__main__":
    main()
