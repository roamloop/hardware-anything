"""Compare two named views against a five-sample synthetic brightness challenge."""

import json
import sys

ROLES = ("top", "wrist")
MAX_AGE_MS = 500


def result(status, reason, observed=()):
    return dict(source="synthetic", status=status, reason=reason,
                observed=list(observed), may_actuate=False)


def check(trace):
    """Given independent challenge and observation metadata, grade this window only."""
    if not isinstance(trace, dict) or trace.get("source") != "synthetic":
        raise ValueError
    if set(trace) - {"source", "plan", "checks_ms", *ROLES}:
        raise ValueError
    plan = trace.get("plan")
    times = trace.get("checks_ms")
    if plan not in (list(ROLES), list(reversed(ROLES))):
        raise ValueError
    if not isinstance(times, list) or len(times) != 5 or any(type(t) is not int or t < 0 for t in times):
        raise ValueError
    if any(b-a <= MAX_AGE_MS for a, b in zip(times, times[1:])):
        raise ValueError  # keep the five acceptance windows disjoint

    levels = {}
    for role in ROLES:
        rows = trace.get(role)
        if rows is None or rows == []:
            return result("UNKNOWN", "missing_" + role)
        if not isinstance(rows, list) or len(rows) > 5:
            raise ValueError
        if len(rows) < 5 or None in rows:
            return result("UNKNOWN", "incomplete_" + role)
        levels[role] = []
        previous = -1
        seen = {}
        for now, row in zip(times, rows, strict=True):
            if not isinstance(row, list) or len(row) != 3 or any(type(n) is not int or n < 0 for n in row):
                raise ValueError
            frame_ms, level, tag = row
            if level > 255 or seen.setdefault(tag, level) != level:
                raise ValueError
            if frame_ms > now or frame_ms <= previous:
                return result("FAIL", "invalid_clock_" + role)
            if now - frame_ms > MAX_AGE_MS:
                return result("FAIL", "stale_" + role)
            levels[role].append(level)
            previous = frame_ms

    # Each stream needs a usable baseline and a return to it after each pulse.
    # Equal tags during quiet periods are normal. Compare both views at each pulse.
    def steady(x, baseline):
        return 5 * abs(x - baseline) <= baseline

    for values in levels.values():
        if values[0] < 40 or any(not steady(values[i], values[0]) for i in (2, 4)):
            return result("UNKNOWN", "poor_baseline_or_recovery")
    observed = []
    for i in (1, 3):
        responders = [r for r in ROLES if 3 * levels[r][i] <= levels[r][0]]
        if len(responders) != 1:
            return result("UNKNOWN", "no_unique_response", observed)
        other = "top" if responders[0] == "wrist" else "wrist"
        if not steady(levels[other][i], levels[other][0]):
            return result("UNKNOWN", "reference_changed", observed)
        observed.append(responders[0])
    if observed[0] == observed[1]:
        return result("UNKNOWN", "same_view_twice", observed)
    if observed != plan:
        return result("FAIL", "reversed_response_order", observed)
    return result("PASS", "matched_this_window", observed)


def unique_keys(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError
    return dict(pairs)


def main():
    try:
        data = sys.stdin.buffer.read(8193)
        if len(data) > 8192:
            raise ValueError
        report = check(json.loads(data.decode("utf-8"), object_pairs_hook=unique_keys))
    except (ValueError, RecursionError):
        print("Expected a synthetic two-view JSON trace, up to 8192 bytes.", file=sys.stderr)
        return 2
    print(json.dumps(report))
    return {"PASS": 0, "FAIL": 1, "UNKNOWN": 3}[report["status"]]


if __name__ == "__main__":
    sys.exit(main())
