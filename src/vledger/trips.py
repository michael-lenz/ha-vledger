# SPDX-License-Identifier: BSD-3-Clause
"""Trips: the spans between standstills (FAH-01 to FAH-07).

A movement event is a change of a movement role that means the vehicle
moved: an odometer or trip counter going up, a position fix that moved. A
standstill is at least T_still without one. A trip runs from the first
movement event after a standstill to the last before the next, refined by
the markers of ignition, plug state, charging state, lock and engine where
they are assigned (FAH-02, ADR-0012, ADR-0021) — never defined by them. A
vehicle reported in use is moving (ADR-0021).

What the sampling cannot show, the trip cannot show either: a stop shorter
than the sampling interval merges into the trip (FAH-06), and a trip's
start is the first sample that moved, not the moment the wheels turned.

A trip carries its own consumption (ADR-0025): fuel from the trip computer
where the vehicle has one, else from the level, and the battery side from
the SoC — each with its error, and a rate only where the quantity exceeds
that error. It is the trip's figure, never the vehicle's (VER-01, VER-10).

A trip's cost is computed when it is read and never stored (ADR-0043):
what it consumed at the last prices known at its start, so a receipt
entered late changes the answer without reopening a finished event.
"""

from __future__ import annotations

import statistics
from bisect import bisect_right
from dataclasses import asdict, dataclass
from datetime import timedelta
from itertools import pairwise
from pathlib import Path

from vledger import __version__, clock, geo, l0, l1, periods, series, stats, temperature
from vledger import config as vconfig
from vledger.layout import Subject
from vledger.series import Fix, Sample, Stream

MEASURED, ESTIMATED, INCOMPLETE = "measured", "estimated", "incomplete"
#: Where a trip's fuel figure was read (ADR-0025, point 2).
TRIP_COMPUTER, FUEL_LEVEL = periods.TRIP_COMPUTER, periods.FUEL_LEVEL   # one spelling (ADR-0049)
#: One step of a trip's rate per 100 km, L or kWh (ADR-0026, point 1): the
#: precision the rate entities display, and the trip computer's own display
#: step. A figure whose error over the distance is within it is shown
#: whatever its sign. A constant, not a threshold.
RATE_STEP = 0.1

#: The lines of one poll land milliseconds apart, in an order Home Assistant
#: chooses. A marker this close to a boundary movement is at it (ISSUE-0031),
#: and a slower role's report this close to a faster role's is of the same
#: poll (ADR-0021, point 4) — well under any sampling interval.
POLL_GRACE = timedelta(seconds=1)


@dataclass(frozen=True)
class Movement:
    t: str
    role: str
    #: The sample's own sampling interval, ``t`` minus its reported_before
    #: (ADR-0011); ``None`` where the stream does not say.
    interval_s: float | None = None


def _interval(t: str, reported_before: str | None) -> float | None:
    if reported_before is None:
        return None
    return (clock.parse(t) - clock.parse(reported_before)).total_seconds()


def in_use_spans(s: Stream) -> list[tuple[str, str, float | None]]:
    """(first report, last report, poll interval) of every span the vehicle
    was reported in use (ADR-0021). The last report is the reported_before of
    the line that leaves the state — the last poll that still saw it — or the
    first report where the stream does not say. A dropout (unavailable,
    unknown) holds the last known state (ADR-0021 point 1): it neither
    opens nor leaves a span."""
    out: list[tuple[str, str, float | None]] = []
    first = None
    for x in s.domain.get("in_use", []):
        if x.state is None:
            continue
        positive = x.state == "in_use"
        if positive and first is None:
            first = x
        elif not positive and first is not None:
            last = x.reported_before
            if last is None or clock.parse(last) < clock.parse(first.t):
                last = first.t
            out.append((first.t, last, _interval(x.t, x.reported_before)))
            first = None
    if first is not None:
        out.append((first.t, first.t, _interval(first.t, first.reported_before)))
    return out


@dataclass
class Trip:
    kind: str
    subject: str
    start: str
    end: str
    quality: str                       # measured, or incomplete across a gap
    distance_km: float | None
    distance_quality: str | None       # measured or estimated
    distance_source: str | None        # odometer, trip_counter, waypoints
    start_position: dict | None
    end_position: dict | None
    start_zone: str | None
    end_zone: str | None
    waypoints: list[dict]
    outside_temperature_c: float | None
    delta_soc_pct: float | None        # estimated, FAH-05
    delta_fuel_l: float | None         # estimated, FAH-05
    delta_fuel_15c_l: float | None     # the same at 15 °C, plausibility only (ADR-0040)
    # The trip's consumption (ADR-0025): the quantity with its error, and the
    # rate on the trip's distance, null where the error swallows it.
    fuel_consumed_l: float | None
    fuel_consumed_quality: str | None  # measured from the trip computer, else estimated
    fuel_consumed_source: str | None   # trip_computer or fuel_level
    fuel_consumed_error_l: float | None
    fuel_refuelled_l: float | None     # the litres a fill inside the trip added, read from the level (ADR-0053)
    fuel_l_per_100km: float | None
    fuel_l_per_100km_quality: str | None
    fuel_l_per_100km_error_pct: float | None
    battery_consumed_kwh: float | None  # estimated always; negative when the battery gained
    battery_consumed_quality: str | None
    battery_consumed_error_kwh: float | None
    battery_kwh_per_100km: float | None
    battery_kwh_per_100km_quality: str | None
    battery_kwh_per_100km_error_pct: float | None
    refined_by: dict                   # {"start": role | None, "end": role | None}
    movements_while_plugged: int       # contradictions, reported (ADR-0012, point 5)
    gaps: int                          # capture gaps inside the trip, whatever their length (ADR-0054)
    version: str


def _moved(a: Fix, b: Fix, min_km: float) -> bool:
    return geo.distance_km(a.latitude, a.longitude, b.latitude, b.longitude) >= min_km


def movements(s: Stream) -> list[Movement]:
    """Every sample that says the vehicle moved, in time order.

    An odometer only counts going up; a trip counter going up counts, going
    down is a reset (FAH-04); a fix counts when it is at least the
    vehicle's ``min_move_m`` from the previous fix, so GPS jitter at rest
    is not a trip (ADR-0030); a span in use counts at its first and its
    last report (ADR-0021).
    """
    min_move_km = float(s.thresholds()["min_move_m"]) / 1000
    out: list[Movement] = []
    for role in ("odometer", "trip_distance"):
        prev: Sample | None = None
        for x in s.series.get(role, []):
            if prev is not None and x.value > prev.value:
                out.append(Movement(x.t, role, _interval(x.t, x.reported_before)))
            prev = x
    prev_fix: Fix | None = None
    for f in s.fixes:
        if prev_fix is not None and _moved(prev_fix, f, min_move_km):
            out.append(Movement(f.t, "position", _interval(f.t, f.reported_before)))
        prev_fix = f
    for first, last, interval in in_use_spans(s):
        out.append(Movement(first, "in_use", interval))
        if last != first:
            out.append(Movement(last, "in_use", interval))
    out.sort(key=lambda m: clock.parse(m.t))
    return out


DISTANCE_ROLES = ("odometer", "trip_distance", "position")


def bridged(s: Stream, moves: list[Movement] | None = None) -> list[l0.Gap]:
    """The capture gaps that are no gap to the trip derivation (ADR-0037):
    the stream's distance source — the first of :data:`DISTANCE_ROLES` it
    holds, FAH-04's order — has a sample at the gap's end that repeats its
    last sample at or before the gap's start, which is how a restart's
    snapshot entry that held through the gap is read (ADR-0035), and no
    movement of any role lies inside the gap. A ``silence`` or ``open`` gap
    has no start line to end it and is never bridged."""
    role = next((r for r in DISTANCE_ROLES
                 if (s.fixes if r == "position" else s.series.get(r))), None)
    if role is None or not s.gaps:
        return []
    samples = s.fixes if role == "position" else s.series[role]
    moved = [clock.parse(m.t) for m in (movements(s) if moves is None else moves)]
    out = []
    for g in s.gaps:
        at_end = next((x for x in samples if x.t == g.end), None)
        before = series.last_at_or_before(samples, g.start)
        lo, hi = clock.parse(g.start), clock.parse(g.end)
        if (at_end is not None and before is not None and series.repeats(before, at_end)
                and not any(lo < tm < hi for tm in moved)):
            out.append(g)
    return out


def _spans(moves: list[Movement], t_still_s: float, gaps: list[l0.Gap],
           in_use: list[tuple[str, str, float | None]] = ()) -> list[tuple[str, str, bool]]:
    """(first movement, last movement, crosses a gap) per trip, ``gaps``
    being the ones not bridged (:func:`bridged`). No standstill lies inside
    a span the vehicle was reported in use (ADR-0021)."""
    if not moves:
        return []
    still = timedelta(seconds=t_still_s)
    gap_ranges = [(clock.parse(g.start), clock.parse(g.end)) for g in gaps]
    use_ranges = [(clock.parse(a), clock.parse(b)) for a, b, _ in in_use]

    def gap_between(ta, tb) -> bool:
        # Two movements of one instant have no time between them for a gap
        # to lie in, even when that instant lies inside one (ISSUE-0177).
        return ta < tb and any(gs < tb and ge > ta for gs, ge in gap_ranges)

    def in_use_throughout(ta, tb) -> bool:
        return any(ua <= ta and tb <= ub for ua, ub in use_ranges)

    spans: list[tuple[str, str, bool]] = []
    start = last = moves[0].t
    incomplete = False
    for m in moves[1:]:
        tl, tm = clock.parse(last), clock.parse(m.t)
        crossed = gap_between(tl, tm)
        if (tm - tl >= still and not in_use_throughout(tl, tm)) or crossed:
            spans.append((start, last, incomplete or gap_between(tl, min(tm, tl + still))))
            start, incomplete = m.t, crossed
        last = m.t
    # A gap inside a trip's standstill leaves its end unknown; one after T_still
    # had elapsed comes after the completed trip, and only the next trip, which
    # began in it, is incomplete. Either way the answer is fixed the moment the
    # trip completes, whatever the stream holds later (ISSUE-0014).
    tl = clock.parse(last)
    spans.append((start, last, incomplete or gap_between(tl, tl + still)))
    return spans


#: The not-driving markers (ADR-0012): a change into one of these domain
#: states ends driving, a change into one of the start states begins it. The
#: lock and the engine only ever start a trip: the car locks itself on
#: driving off, and an engine stops while the car drives on (ADR-0021).
END_MARKERS = {"ignition": "off", "plug_state": "plugged", "charging_state": "charging"}
START_MARKERS = {"ignition": "on", "plug_state": "unplugged", "engine": "running",
                 "lock": "unlocked"}

#: The domain states in which the vehicle cannot drive.
NOT_DRIVING = {"plug_state": "plugged", "charging_state": "charging"}


@dataclass(frozen=True)
class Marker:
    t: str
    role: str


def markers(s: Stream, wanted: dict[str, str]) -> list[Marker]:
    """Every change into a wanted domain state, in time order. A change is
    judged against the last known state: unavailable and unknown hold, so a
    sensor dropping out and coming back says nothing (ADR-0008)."""
    out: list[Marker] = []
    for role, target in wanted.items():
        known = None
        for x in s.domain.get(role, []):
            if x.state is None:
                continue
            if x.state != known and x.state == target:
                out.append(Marker(x.t, role))
            known = x.state
    out.sort(key=lambda m: clock.parse(m.t))
    return out


def _refine(start: str, end: str, t_still_s: float, starts: list[Marker],
            ends: list[Marker], floor: str | None) -> tuple[str, str, dict]:
    """The latest start marker within T_still before the first movement
    starts the trip; the earliest end marker within T_still after the last
    ends it (ADR-0012). Each is a time the vehicle was not driving, so each
    bounds the true boundary and the closest is the best. Never the sole
    criterion — without movement there is no trip — and never across the
    previous trip's end, ``floor``.

    A marker written in the same poll as the boundary movement, within
    :data:`POLL_GRACE` on its far side, bounds the trip too (ISSUE-0031):
    it moves no boundary, since the movement is the outer line, but
    ``refined_by`` names it."""
    still = timedelta(seconds=t_still_s)
    ts, te = clock.parse(start), clock.parse(end)
    lo = clock.parse(floor) if floor else None
    by = {"start": None, "end": None}
    for m in reversed(starts):
        tm = clock.parse(m.t)
        if tm > ts + POLL_GRACE:
            continue
        if ts - tm <= still and (lo is None or tm > lo):
            start, by["start"] = min(start, m.t, key=clock.parse), m.role
        break
    for m in ends:
        tm = clock.parse(m.t)
        if tm < te - POLL_GRACE:
            continue
        if tm - te <= still:
            end, by["end"] = max(end, m.t, key=clock.parse), m.role
        break
    return start, end, by


def _role_intervals(s: Stream, lo: str | None, hi: str) -> dict[str, float]:
    """Per movement role, the median of the sampling intervals the stream
    measures for it (ADR-0011) from ``lo`` (the previous trip's end, or the
    stream's start) to ``hi``. The window is the same whether the stream is
    derived at once or from the last trip on, so the answer is too."""
    tlo, thi = (clock.parse(lo) if lo else None), clock.parse(hi)

    def inside(t: str) -> bool:
        tt = clock.parse(t)
        return (tlo is None or tt >= tlo) and tt <= thi

    found: dict[str, list[float]] = {}
    for role in ("odometer", "trip_distance"):
        for x in s.series.get(role, []):
            if x.reported_before and inside(x.t):
                found.setdefault(role, []).append(_interval(x.t, x.reported_before))
    for f in s.fixes:
        if f.reported_before and inside(f.t):
            found.setdefault("position", []).append(_interval(f.t, f.reported_before))
    for first, _, interval in in_use_spans(s):
        if interval is not None and inside(first):
            found.setdefault("in_use", []).append(interval)
    return {role: statistics.median(v) for role, v in found.items()}


def in_use_now(s: Stream) -> bool:
    """Whether the stream ends with the vehicle reported in use: a span
    with no line leaving it yet, so the movement it is goes on (ADR-0021)."""
    known = [x.state for x in s.domain.get("in_use", []) if x.state is not None]
    return bool(known) and known[-1] == "in_use"


def in_use_since(s: Stream, t: str, still: timedelta) -> bool:
    """Whether the vehicle is in use at the stream's last line in a span
    that began less than ``still`` after ``t`` — the use that keeps a trip
    ending at ``t`` going. A use that began later is the next trip's, and
    ends no earlier trip (ADR-0048, point 3)."""
    if not in_use_now(s):
        return False
    first = in_use_spans(s)[-1][0]
    return clock.parse(first) - clock.parse(t) < still


def running_now(s: Stream) -> bool:
    """Whether the stream ends with the vehicle reported running or in use
    — the engine running, the ignition on, or in use (ADR-0048, point 1):
    what tells a departure from a door."""
    for role, positive in (("engine", "running"), ("ignition", "on")):
        known = [x.state for x in s.domain.get(role, []) if x.state is not None]
        if known and known[-1] == positive:
            return True
    return in_use_now(s)


def _moving_until(moves: list[Movement], intervals: dict[str, float]) -> str:
    """The time the vehicle stopped moving: the last movement, unless it is a
    slower role's late report (ADR-0021, point 4). A role is slower when its
    measured interval is longer; a report is late when it follows the last
    movement of a faster role by no more than its own interval — the old
    value was last heard no later than that movement (:data:`POLL_GRACE`
    for lines of one poll). The faster role stopped changing first, so the
    vehicle had stopped by then."""
    ms = sorted(moves, key=lambda m: clock.parse(m.t))
    i = len(ms) - 1
    while i > 0:
        m = ms[i]
        if m.interval_s is None or m.role not in intervals:
            break
        faster = [f for f in ms[:i] if f.role != m.role
                  and intervals.get(f.role, intervals[m.role]) < intervals[m.role]]
        if not faster or clock.parse(m.t) - clock.parse(faster[-1].t) > timedelta(seconds=m.interval_s) + POLL_GRACE:
            break
        i -= 1
    return ms[i].t


def _while_plugged(s: Stream, moves: list[Movement]) -> int:
    """How many movements fall where plug or charging state says the vehicle
    could not drive — sample timing, or a wrong mapping (ADR-0012, point 5)."""
    known = {role: [(clock.parse(x.t), x.state) for x in s.domain.get(role, [])
                    if x.state is not None]
             for role in NOT_DRIVING}
    burst = timedelta(seconds=series.BURST_S)
    n = 0
    for m in moves:
        tm = clock.parse(m.t)
        for role, state in NOT_DRIVING.items():
            i = bisect_right(known[role], tm, key=lambda k: k[0])
            # The plug line of the arrival's own upload precedes its movement
            # lines by milliseconds: that is the stop, not a drive (ISSUE-0073).
            if i and known[role][i - 1][1] == state and tm - known[role][i - 1][0] > burst:
                n += 1
                break
    return n


def _start_value(s: Stream, samples: list, start: str):
    """The value a trip starts from: the last sample before its first
    movement — unless a capture gap lies between the two, or there is none,
    in which case the sample at the start itself. Nothing is read across a
    gap (ABL-04)."""
    before = series.last_before(samples, start)
    if before is None or series.gap_between(s, before.t, start):
        return series.last_at_or_before(samples, start)
    return before


def _distance(s: Stream, start: str, end: str, waypoints: list[Fix], odometer: bool = True
              ) -> tuple[float | None, str | None, str | None]:
    """FAH-04 as ADR-0077 reads it: the trip counter where it is monotone over
    the trip and within one odometer step of the odometer's difference, else
    the odometer's difference, else the monotone counter alone, else the
    straight lines between waypoints. The odometer at the end is a sample at
    or after the start: the one from before the trip is where it began, not
    where it ended (ISSUE-0104), as :func:`_readings` and
    :func:`_trip_computer` read their end values. Without ``odometer`` the
    odometer's difference is not the trip's own (ADR-0077, point 2) and the
    order goes on as though there were no odometer."""
    odo = s.series.get("odometer", []) if odometer else []
    before = _start_value(s, odo, start)
    at_end = series.last_at_or_before(odo, end)
    if at_end is not None and clock.parse(at_end.t) < clock.parse(start):
        at_end = None
    by_odometer = (round(at_end.value - before.value, 3)
                   if before and at_end and at_end.value >= before.value else None)
    counter = s.series.get("trip_distance", [])
    before = _start_value(s, counter, start)
    inside = series.between(counter, start, end)
    by_counter = None
    if before and inside:
        values = [before.value] + [x.value for x in inside]
        if all(b >= a for a, b in pairwise(values)):
            by_counter = round(values[-1] - values[0], 3)
    if by_odometer is not None and by_counter is not None:
        step = _odometer_step(odo)
        if step is not None and abs(by_counter - by_odometer) <= step:
            return by_counter, MEASURED, "trip_counter"
    if by_odometer is not None:
        return by_odometer, MEASURED, "odometer"
    if by_counter is not None:
        return by_counter, MEASURED, "trip_counter"
    if len(waypoints) >= 2:
        km = sum(geo.distance_km(a.latitude, a.longitude, b.latitude, b.longitude)
                 for a, b in pairwise(waypoints))
        return round(km, 3), ESTIMATED, "waypoints"
    return None, None, None


def _readings(s: Stream, role: str, start: str, end: str, settle_s: float
              ) -> tuple[Sample, Sample] | None:
    """The samples a trip's delta is taken from: the value before it and
    the value once settled after it — the latest sample not later than
    T_settle past the arrival ``end``, and not later than a charge or a
    fill begun since (ADR-0051): for the SoC the sample before the next
    ``charging`` marker, for either role the sample before its next rise.
    ``None`` without both."""
    samples = s.series.get(role, [])
    before = _start_value(s, samples, start)
    after = series.last_at_or_before(samples, _end_limit(s, role, end, settle_s))
    if before is None or after is None or clock.parse(after.t) < clock.parse(start):
        return None
    return before, after


def _end_limit(s: Stream, role: str, end: str, settle_s: float) -> str:
    """The latest time a trip's value after may be read at (ADR-0051):
    ``settle_s`` past ``end``, or the instant before the first ``charging``
    marker or rise of the role that follows the arrival — the arrival's
    own upload included, whose charging line may precede its last line by
    milliseconds."""
    settled = _settled(end, settle_s)
    lo, hi = clock.parse(end) - timedelta(seconds=series.BURST_S), clock.parse(settled)
    bounds = []
    if role == "soc":
        bounds += [clock.parse(k.t) for k in markers(s, {"charging_state": "charging"})
                   if lo < clock.parse(k.t) <= hi]
    samples = s.series.get(role, [])
    for a, b in pairwise(samples):
        tb = clock.parse(b.t)
        if lo < tb <= hi and b.value > a.value:
            bounds.append(tb)
            break
        if tb > hi:
            break
    if not bounds:
        return settled
    return clock.to_text(min(bounds) - timedelta(milliseconds=1))


def _delta(s: Stream, role: str, start: str, end: str, settle_s: float) -> float | None:
    """Value after the trip (settled) minus the value before it — estimated
    always (FAH-05)."""
    pair = _readings(s, role, start, end, settle_s)
    return round(pair[1].value - pair[0].value, 3) if pair else None


def _settled(end: str, settle_s: float) -> str:
    return clock.to_text(clock.parse(end) + timedelta(seconds=settle_s))


def _trip_computer(s: Stream, start: str, end: str, settle_s: float
                   ) -> tuple[float, float] | None:
    """(fuel used, its error) as the trip computer measures them (ADR-0025,
    point 2): the fuel since the counter's reset is trip_distance × the
    average / 100 at a reading, and the trip's fuel is that at the settled
    end minus that before the start — zero where the counter went down in
    between, its reset. The error is half the average's display step over
    the distance at each reading. ``None`` without both roles, or without
    a reading on either side of the trip — the distance's end reading at or
    after the start, since the distance is what moved; the average's the
    value in effect at the settled end, whenever it was sampled: an
    unchanged average writes no line (ADR-0011) and is a reading still
    (ADR-0049, point 3), and only a capture gap unreads it (ABL-04)."""
    dist, avg = s.series.get("trip_distance", []), s.series.get("trip_consumption", [])
    if not dist or not avg:
        return None
    settled = _settled(end, settle_s)
    d0, a0 = _start_value(s, dist, start), _start_value(s, avg, start)
    d1, a1 = series.last_at_or_before(dist, settled), series.in_effect(s, "trip_consumption", settled)
    if (d0 is None or a0 is None or d1 is None or a1 is None
            or clock.parse(d1.t) < clock.parse(start)):
        return None
    reset = any(b.value < a.value for a, b in pairwise(series.between(dist, d0.t, d1.t)))
    before = 0.0 if reset else d0.value * a0.value / 100
    half_step = float(s.thresholds()["trip_consumption_step_l_per_100km"]) / 2
    error = half_step * ((0.0 if reset else d0.value) + d1.value) / 100
    return d1.value * a1.value / 100 - before, error


def _refuelled_inside(s: Stream, start: str, until: str) -> list[float]:
    """The sensor deltas of the refuelling candidates that lie inside a
    trip: begun at or after ``start``, settled by ``until`` (ADR-0053)."""
    from vledger import refuellings  # it imports this module

    lo, hi = clock.parse(start), clock.parse(until)
    return [e.sensor_delta_l for e in refuellings.derive(s, completed_only=True)
            if e.sensor_delta_l is not None and e.settled_at is not None
            and lo <= clock.parse(e.start) and clock.parse(e.settled_at) <= hi]


def rate(used: float | None, error: float | None, km: float | None
          ) -> tuple[float | None, float | None]:
    """(the rate per 100 km, its error as a share of it): the rate over a
    distance where the quantity exceeds its own error, or where that error
    over the distance is within one step of the rate (ADR-0026, point 1);
    the share whenever the quantity is not zero."""
    if used is None or error is None:
        return None, None
    share = round(error / abs(used) * 100, 1) if used else None
    if not km or (abs(used) <= error and error / km * 100 > RATE_STEP):
        return None, share
    return round(used / km * 100, 3) + 0.0, share   # + 0.0: no negative zero


def _consumption(s: Stream, start: str, end: str, values_until: str, settle_s: float,
                 crossed: bool, km: float | None, km_quality: str | None,
                 delta_soc: float | None, delta_fuel: float | None) -> dict:
    """The consumption keys of a trip (ADR-0025): fuel from the trip
    computer, read up to the arrival's last sample like the distance, else
    from the level with the resolution known, read from the arrival
    (ADR-0051); the battery side from the SoC delta; a trip across a gap
    is incomplete in all."""
    p = s.parameters()
    gap = INCOMPLETE if crossed else None
    fuel = fuel_q = source = fuel_err = None
    computed = _trip_computer(s, start, values_until, settle_s)
    res = p.get("fuel_level_resolution_l")
    refuelled = None
    if computed is not None:
        (fuel, fuel_err), fuel_q, source = computed, periods.weakest(MEASURED, gap), TRIP_COMPUTER
    elif delta_fuel is not None and res:
        # The level delta is bought minus burnt: add back what went in (ADR-0053).
        fills = _refuelled_inside(s, start, _end_limit(s, "fuel_level", end, settle_s))
        refuelled = round(sum(fills), 3) if fills else None
        fuel, fuel_err = -delta_fuel + sum(fills), 2 * float(res) * (1 + len(fills))
        fuel_q, source = periods.weakest(ESTIMATED, gap), FUEL_LEVEL
    fuel_rate, fuel_share = rate(fuel, fuel_err, km)
    battery = battery_q = battery_err = None
    capacity = p.get("battery_net_kwh")
    if delta_soc is not None and capacity:
        battery = -delta_soc / 100 * float(capacity)
        battery_err = 2 * float(p.get("soc_resolution_pct") or 0) / 100 * float(capacity)
        battery_q = periods.weakest(ESTIMATED, gap)
    battery_rate, battery_share = rate(battery, battery_err, km)

    def r(x, digits=3):
        return None if x is None else round(x, digits) + 0.0   # no negative zero

    return {
        "fuel_consumed_l": r(fuel), "fuel_consumed_quality": fuel_q,
        "fuel_consumed_source": source, "fuel_consumed_error_l": r(fuel_err),
        "fuel_refuelled_l": refuelled,
        "fuel_l_per_100km": fuel_rate,
        "fuel_l_per_100km_quality": periods.weakest(fuel_q, km_quality) if fuel_rate is not None else None,
        "fuel_l_per_100km_error_pct": fuel_share if fuel_rate is not None else None,
        "battery_consumed_kwh": r(battery), "battery_consumed_quality": battery_q,
        "battery_consumed_error_kwh": r(battery_err),
        "battery_kwh_per_100km": battery_rate,
        "battery_kwh_per_100km_quality": (periods.weakest(battery_q, km_quality)
                                          if battery_rate is not None else None),
        "battery_kwh_per_100km_error_pct": battery_share if battery_rate is not None else None,
    }


def _odometer_step(odo: list[Sample]) -> float | None:
    """The odometer's step: the place of its finest decimal — 1 km for one
    that reports whole kilometres, 0.1 for tenths (ADR-0055). ``None``
    without a sample."""
    if not odo:
        return None
    places = 0
    for x in odo:
        text = f"{x.value:.6f}".rstrip("0").rstrip(".")
        places = max(places, len(text.split(".")[1]) if "." in text else 0)
    return 10 ** -places


def _trip(s: Stream, start: str, end: str, values_until: str, crossed: bool,
          refined_by: dict, moves: list[Movement], settle: float, odometer: bool = True) -> Trip:
    """A trip from its boundaries: its time runs from ``start`` to ``end``,
    its values are read up to ``values_until`` — a late report still
    belongs to it. ``odometer``: whether the odometer's difference is the
    trip's own (:func:`_odometer_own`)."""
    # Where the vehicle was before it moved, then every fix while moving.
    start_fix = series.last_before(s.fixes, start) or series.last_at_or_before(s.fixes, start)
    inside = series.between(s.fixes, start, values_until)
    waypoints = ([start_fix] if start_fix and start_fix not in inside else []) + inside
    end_fix = waypoints[-1] if waypoints else None
    km, kq, ksrc = _distance(s, start, values_until, waypoints, odometer)
    temp = series.mean(series.between(s.series.get("outside_temperature", []), start, end))
    # The deltas are read from the arrival, not from a late report (ADR-0051).
    delta_soc = _delta(s, "soc", start, end, settle)
    delta_fuel = _delta(s, "fuel_level", start, end, settle)
    fuel_readings = _readings(s, "fuel_level", start, end, settle) or (None, None)
    return Trip(
        kind="trip", subject=s.subject.id, start=start, end=end,
        quality=INCOMPLETE if crossed else MEASURED,
        distance_km=km, distance_quality=kq, distance_source=ksrc,
        start_position=series.fix_dict(start_fix), end_position=series.fix_dict(end_fix),
        start_zone=start_fix.zone if start_fix else None,
        end_zone=end_fix.zone if end_fix else None,
        waypoints=[series.fix_dict(f) for f in waypoints],
        outside_temperature_c=temp,
        delta_soc_pct=delta_soc,
        delta_fuel_l=delta_fuel,
        delta_fuel_15c_l=temperature.Source(s).delta_15c(*fuel_readings),
        **_consumption(s, start, end, values_until, settle, crossed, km, kq, delta_soc, delta_fuel),
        refined_by=refined_by,
        movements_while_plugged=_while_plugged(s, moves),
        gaps=len(series.gaps_inside(s, start, values_until)),
        version=__version__,
    )


def derive(s: Stream, *, completed_only: bool = False) -> list[Trip]:
    """Every trip in the stream, in order (FAH-01 to FAH-07).

    With ``completed_only``, only trips whose standstill has elapsed —
    T_still after the last movement, judged by the stream's last line, not
    by the clock, so the answer is the same whenever it is asked (ABL-01)
    — which is what L1 holds (ADR-0009). A vehicle that reports once per
    driving cycle is read as legs instead (ADR-0024).
    """
    if s.parameters().get("movement_reporting") == "per_cycle":
        return _derive_per_cycle(s, completed_only=completed_only)
    thr = s.thresholds()
    t_still = float(thr["t_still_s"])
    settle = float(thr["t_settle_s"])
    out: list[Trip] = []
    moves = movements(s)
    use = in_use_spans(s)
    if in_use_now(s) and use and s.last_t:
        # Still in use as far as the stream knows: movement up to its end.
        use[-1] = (use[-1][0], s.last_t, use[-1][2])
    skip = bridged(s, moves)
    spans = _spans(moves, t_still, [g for g in s.gaps if g not in skip], use)
    starts, ends = markers(s, START_MARKERS), markers(s, END_MARKERS)
    if completed_only and spans and s.last_t:
        first, last, crossed = spans[-1]
        if (clock.parse(s.last_t) - clock.parse(last) < timedelta(seconds=t_still)
                or in_use_since(s, last, timedelta(seconds=t_still))):
            spans = spans[:-1]
    # A stream read from a cursor begins where L1's last trip ended: that
    # end is the floor, as the previous trip's is in a rebuild (ISSUE-0056).
    floor = s.since
    for first, last, crossed in spans:
        inside_moves = [m for m in moves
                        if clock.parse(first) <= clock.parse(m.t) <= clock.parse(last)]
        until = _moving_until(inside_moves, _role_intervals(s, floor, last))
        start, end, refined_by = _refine(first, until, t_still, starts, ends, floor)
        floor = end
        out.append(_trip(s, start, end, max(end, last, key=clock.parse), crossed,
                         refined_by, inside_moves, settle))
    return out


# --- vehicles that report once per driving cycle (ADR-0024) -----------------

#: What says a leg has begun: the start markers of ADR-0012 and ADR-0021 —
#: the trip counter's reset joins them below.
DEPARTURE_MARKERS = {"lock": "unlocked", "engine": "running", "ignition": "on",
                     "plug_state": "unplugged"}


@dataclass(frozen=True)
class Leg:
    departure: str | None      # None: the leg's start is unknown
    departed_by: str | None    # the role whose marker set it
    arrival: str               # the arrival's first sample
    last: str                  # its last sample: a slower role's late report
    moves: tuple[Movement, ...]


def _departure_markers(s: Stream) -> list[Marker]:
    """Every departure marker, in time order: the start markers, and the
    trip counter going down — its reset comes with a departure (FAH-04)."""
    out = markers(s, DEPARTURE_MARKERS)
    prev = None
    for x in s.series.get("trip_distance", []):
        if prev is not None and x.value < prev.value:
            out.append(Marker(x.t, "trip_distance"))
        prev = x
    out.sort(key=lambda m: clock.parse(m.t))
    return out


def _after_before(t: str, lo: str | None, hi: str) -> bool:
    tt = clock.parse(t)
    return (lo is None or tt > clock.parse(lo)) and tt < clock.parse(hi)


def _measured(s: Stream) -> list[tuple[str, str, float]]:
    """(time, role, interval) of every movement-role sample whose interval
    the stream measures (ADR-0011), in time order. A value that replaces a
    dropout measures the dropout, not the role's cadence, and is left out
    (ADR-0052)."""
    def real(role: str, x) -> bool:
        # The value it replaces was a dropout, reported when the sensor
        # dropped out: that is what reported_before then names.
        if not x.reported_before:
            return False
        lo, hi = clock.parse(x.reported_before), clock.parse(x.t)
        return not any(lo <= clock.parse(d) < hi for d in s.dropouts.get(role, []))

    out = []
    for role in ("odometer", "trip_distance"):
        out += [(x.t, role, _interval(x.t, x.reported_before)) for x in s.series.get(role, []) if real(role, x)]
    out += [(f.t, "position", _interval(f.t, f.reported_before)) for f in s.fixes if real("position", f)]
    out.sort(key=lambda x: clock.parse(x[0]))
    return out


def _medians(measured: list[tuple[str, str, float]], lo: str | None, hi: str) -> dict[str, float]:
    """Per movement role, the median interval measured after ``lo`` and up
    to ``hi`` — where the ranking window starts and the sample."""
    found: dict[str, list[float]] = {}
    tlo, thi = (clock.parse(lo) if lo else None), clock.parse(hi)
    for t, role, interval in measured:
        tt = clock.parse(t)
        if (tlo is None or tt > tlo) and tt <= thi:
            found.setdefault(role, []).append(interval)
    return {role: statistics.median(v) for role, v in found.items()}


def _fastest(measured: list[tuple[str, str, float]], lo: str | None, hi: str) -> str | None:
    """The movement role with the shortest median interval measured after
    ``lo`` and up to ``hi`` — where the ranking window starts and the
    sample — or ``None`` where none is measured."""
    found = _medians(measured, lo, hi)
    return min(found, key=lambda r: (found[r], r)) if found else None


def fastest_interval(s: Stream, t: str) -> float | None:
    """The median interval of the fastest movement role at ``t``, ranked
    as ADR-0024 point 2 ranks it: from the end of the last trip before
    ``t`` to ``t``. ``None`` where the stream measures none. Reads the
    stream from its beginning up to ``t``, whatever ``s`` was loaded with,
    so the live path answers as a rebuild does (ABL-01)."""
    full = series.load(s.base, s.subject, until=t) if s.base else s
    ends = [x.end for x in derive(full, completed_only=True) if clock.parse(x.end) < clock.parse(t)]
    lo = max(ends, key=clock.parse) if ends else None
    found = _medians(_measured(full), lo, t)
    return min(found.values()) if found else None


def late_report_window(s: Stream, t: str) -> float:
    """How late a slow movement role may still report a stop at ``t``: the
    95th percentile of the real sampling intervals of the movement roles
    measured up to ``t`` (ADR-0052), at least an upload's burst
    (ADR-0057, point 3)."""
    found: dict[str, list[float]] = {}
    limit = clock.parse(t)
    for tt, role, interval in _measured(s):
        if clock.parse(tt) <= limit:
            found.setdefault(role, []).append(interval)
    summaries = [stats.intervals_of(v) for v in found.values()]
    return max([series.BURST_S, *(x.p95_s for x in summaries if x is not None)])


def _legs(s: Stream, anchor: str | None, exit_window_s: float, still: timedelta
          ) -> tuple[list[Leg], list[Marker], list[str]]:
    """The legs of a per-cycle stream after ``anchor`` — the previous trip's
    end, an arrival — the departure markers that are not exits or doors,
    and the first report of every span in use after it (ADR-0074).

    Only a sample of the fastest movement role opens an arrival, joining
    the current one while no departure marker lies between; the roles are
    ranked over the intervals measured since the last sample the anchor's
    arrival holds. A slower
    role's sample belongs to the latest arrival before it when no
    departure lies between, else to the next one after it when none lies
    between those, else it opens its own. A sample with no departure
    between it and the anchor belongs to the arrival the anchor is, which
    is already read. An unlock within ``exit_window_s`` of an arrival is
    getting out; one that ``still`` later has produced no sign of driving
    — another marker, an in-use report, a movement — was a door
    (ADR-0050), and until the stream has reached that line it is a
    departure as any other."""
    after = (lambda t: True) if anchor is None else (lambda t: clock.parse(t) > clock.parse(anchor))
    moves = [m for m in movements(s) if m.role != "in_use" and after(m.t)]
    marks = [k for k in _departure_markers(s) if after(k.t)]
    in_use_first = [first for first, _, _ in in_use_spans(s) if after(first)]
    measured = _measured(s)
    window = timedelta(seconds=exit_window_s)

    def ranked(lo: str | None) -> dict[Movement, bool]:
        out = {}
        for m in moves:
            role = _fastest(measured, lo, m.t)
            out[m] = role is None or m.role == role
        return out

    fast = ranked(anchor)

    def near(a: str, b: str) -> bool:
        return abs(clock.parse(a) - clock.parse(b)) <= window

    signs = sorted([k.t for k in marks if k.role != "lock"] + in_use_first + [m.t for m in moves],
                   key=clock.parse)

    def driven(after, until) -> bool:
        return any(after < clock.parse(x) <= until for x in signs)

    def door(k: Marker) -> bool:
        # An unlock nothing drove after within T_still is a door (ADR-0050);
        # another marker is one only when a later marker precedes the next
        # movement — a drive ends in an arrival, a door in the next
        # departure (ADR-0057, point 1).
        t = clock.parse(k.t)
        if s.last_t is None or clock.parse(s.last_t) < t + still or driven(t, t + still):
            return False
        if k.role == "lock":
            return True
        next_move = next((clock.parse(m.t) for m in moves if clock.parse(m.t) > t), None)
        return any(t < clock.parse(x.t) and (next_move is None or clock.parse(x.t) < next_move)
                   for x in marks if x is not k) and next_move is not None

    def anchored() -> list[str]:
        return [m.t for m in moves if fast[m]] + ([anchor] if anchor else [])

    anchors = anchored()

    departed_signs = sorted([k.t for k in marks if k.role != "lock"] + in_use_first, key=clock.parse)

    def exit_(k: Marker) -> bool:
        # An unlock near an arrival is getting out — before the arrival only
        # when no departure marker or in-use report lies between; the
        # arrival's own upload is no such sign (ADR-0057, point 2).
        t = clock.parse(k.t)
        for a in anchors:
            ta = clock.parse(a)
            if abs(ta - t) <= window and not (
                    ta > t and any(t < clock.parse(x) < ta for x in departed_signs)):
                return True
        return False

    def departing() -> list[Marker]:
        return [k for k in marks if not door(k) and not (k.role == "lock" and exit_(k))]

    def arrival_of(a: list[Movement]) -> str:
        return next((m.t for m in a if fast[m]), a[0].t)

    def grouped(departures: list[Marker]) -> list[list[Movement]]:
        def departs_between(a: str | None, b: str) -> bool:
            return any(_after_before(k.t, a, b) or k.t == b for k in departures)

        # Arrivals opened and joined by the fastest role.
        arrivals: list[list[Movement]] = []
        for m in (m for m in moves if fast[m]):
            if not arrivals:
                if anchor is not None and not departs_between(anchor, m.t):
                    continue                 # the anchor's own, already read
                arrivals.append([m])
            elif departs_between(arrivals[-1][-1].t, m.t):
                arrivals.append([m])
            else:
                arrivals[-1].append(m)
        # Each slower sample by the departures around it.
        for m in (m for m in moves if not fast[m]):
            before = [a for a in arrivals if clock.parse(a[0].t) <= clock.parse(m.t)]
            prev_t = before[-1][0].t if before else anchor
            if prev_t is not None and not departs_between(prev_t, m.t):
                if before:
                    before[-1].append(m)
                continue                     # the anchor's: already read
            later = [a for a in arrivals if clock.parse(a[0].t) > clock.parse(m.t)]
            if later and not departs_between(m.t, later[0][0].t):
                later[0].append(m)
                continue
            arrivals.append([m])
            arrivals.sort(key=lambda a: clock.parse(a[0].t))
        for a in arrivals:
            a.sort(key=lambda m: clock.parse(m.t))
        return arrivals

    departures = departing()
    # The roles are ranked from the last movement sample the previous trip
    # owns — the anchor, or a later report of its arrival before the next
    # departure — not from its end: an interval such a report measures is
    # that trip's upload, not the role's cadence (ADR-0074, point 2;
    # ISSUE-0078). It is known before the next departure, so the live path
    # ranks as a rebuild does.
    owned = [m.t for m in moves
             if not any(_after_before(k.t, anchor, m.t) or k.t == m.t for k in departures)]
    if anchor is not None and owned:
        fast = ranked(max(owned, key=clock.parse))
        anchors = anchored()
        departures = departing()
    arrivals = grouped(departures)
    # An arrival no sample of the fastest role opened — the ranking moved
    # between the previous stop and this one — is an arrival still, and
    # the exit window is measured from it (ISSUE-0077). Fewer departures
    # only merge groups, whose arrivals are anchors already: one pass more.
    opened = [arrival_of(a) for a in arrivals if arrival_of(a) not in anchors]
    if opened:
        anchors += opened
        departures = departing()
        arrivals = grouped(departures)
    legs: list[Leg] = []
    previous = anchor
    for a in arrivals:
        arrival = arrival_of(a)
        unlocks = [k for k in departures if k.role == "lock" and _after_before(k.t, previous, arrival)]
        if unlocks:
            dep, by = unlocks[-1].t, "lock"
        else:
            others = [(k.t, k.role) for k in departures
                      if k.role != "lock" and _after_before(k.t, previous, arrival)]
            others += [(t, "in_use") for t in in_use_first if _after_before(t, previous, arrival)]
            dep, by = min(others, key=lambda x: clock.parse(x[0])) if others else (None, None)
        legs.append(Leg(dep, by, arrival, a[-1].t, tuple(a)))
        previous = arrival
    return legs, departures, in_use_first


def _derive_per_cycle(s: Stream, *, completed_only: bool) -> list[Trip]:
    """Trips of a vehicle that reports once per driving cycle (ADR-0024):
    legs from a departure to an arrival, one trip while the stops between
    them — from an arrival to the next departure — are shorter than
    T_still. Read trip by trip, each from the previous trip's end, as the
    live path reads them from its cursor. Nothing is read across a capture
    gap: a gap in a stop ends the trip, one inside it makes it incomplete."""
    thr = s.thresholds()
    still = timedelta(seconds=float(thr["t_still_s"]))
    settle = float(thr["t_settle_s"])
    window = float(thr["exit_window_s"])
    out: list[Trip] = []
    anchor = s.since
    while True:
        legs, departures, in_use_first = _legs(s, anchor, window, still)
        if not legs:
            break
        group = [legs[0]]
        complete = False
        for leg in legs[1:]:
            begin = leg.departure or leg.arrival
            if (clock.parse(begin) - clock.parse(group[-1].arrival) < still
                    and not series.gap_between(s, group[-1].arrival, begin)):
                group.append(leg)
            else:
                complete = True
                break
        last = group[-1].arrival
        if not complete:
            nxt = [k.t for k in departures if clock.parse(k.t) > clock.parse(last)]
            nxt += [t for t in in_use_first if clock.parse(t) > clock.parse(last)]
            pending = min(nxt, key=clock.parse) if nxt else None
            complete = bool(s.last_t) and not (
                clock.parse(s.last_t) - clock.parse(last) < still or in_use_since(s, last, still)
                or (pending and clock.parse(pending) - clock.parse(last) < still))
        if completed_only and not complete:
            break
        first = group[0]
        start = first.departure or first.arrival
        # A gap too short to hide a standstill leaves the trip measured (ADR-0054).
        crossed = series.long_gap_inside(s, start, group[-1].last, still.total_seconds())
        # The last arrival's uploads are the stop, not drives while plugged.
        moves = [m for leg in group[:-1] for m in leg.moves]
        out.append(_trip(s, start, last, group[-1].last, crossed,
                         {"start": first.departed_by, "end": None}, moves, settle,
                         _odometer_own(s, start, anchor, window)))
        if not complete:
            break
        anchor = last
    return out


def _odometer_own(s: Stream, start: str, previous: str | None, exit_window_s: float) -> bool:
    """Whether a per-cycle trip from ``start`` may read the odometer's
    difference (ADR-0077, point 2): only where the odometer's sample before
    the trip is no older than ``previous``, the previous trip's last arrival
    — a sample that arrival holds, or a later one. One the arrival holds may
    precede its first sample of the fastest role, in the same upload: no
    departure marker lies between the two, an unlock within
    ``exit_window_s`` of the arrival — getting out — aside. An older sample
    spans a trip the odometer reported nothing for. The first trip of a
    stream has no previous one and is read as before. Read from a cursor,
    the lines between that sample and the cursor are read from L0, so the
    live path answers as a rebuild does (ABL-01)."""
    if previous is None:
        return True
    before = _start_value(s, s.series.get("odometer", []), start)
    hi = clock.parse(previous)
    if before is None or clock.parse(before.t) >= hi:
        return True
    lo = clock.parse(before.t)
    w = s
    if s.since is not None and s.base is not None and lo < clock.parse(s.since):
        w = series.load(s.base, s.subject, since=before.t, until=previous)
    window = timedelta(seconds=exit_window_s)
    return not any(lo < clock.parse(k.t) <= hi
                   and not (k.role == "lock" and hi - clock.parse(k.t) <= window)
                   for k in _departure_markers(w))


def late_at_arrival(base: Path, subject: Subject, cursor: str, read_from: str) -> bool:
    """Whether a per-cycle vehicle's stream holds, after ``cursor`` — the
    last trip's end in L1, its last arrival — a movement event (step 1, in
    use aside) that came after ``read_from``, how far L0 had been read when
    L1 was last written, with no departure marker between the cursor and
    it: per-cycle step 1 gives it to that arrival, which a batch run reads
    and the trip L1 holds did not (ADR-0077, point 3). Appending alone
    would then no longer write what a batch run writes, and the live path
    rebuilds."""
    config = l1.latest_config(base, subject)
    if vconfig.parameters_of(config).get("movement_reporting") != "per_cycle":
        return False
    through = l1.l0_through(base, subject)
    if through is None or clock.parse(through) <= clock.parse(read_from):
        return False
    s = series.load(base, subject, since=cursor)
    thr = s.thresholds()
    _, departures, _ = _legs(s, cursor, float(thr["exit_window_s"]),
                             timedelta(seconds=float(thr["t_still_s"])))
    lo, seen = clock.parse(cursor), clock.parse(read_from)
    for m in movements(s):
        tm = clock.parse(m.t)
        if m.role == "in_use" or tm <= lo or tm <= seen:
            continue
        if not any(lo < clock.parse(k.t) <= tm for k in departures):
            return True
    return False


def _pending_departure(s: Stream) -> str | None:
    """The departure of the leg a per-cycle vehicle's next arrival will
    close, by the leg rule (ADR-0024, step 3) after the last arrival: the
    latest departing unlock, else the earliest other marker or first in-use
    report. ``None`` where nothing departed since."""
    thr = s.thresholds()
    done = derive(s)
    anchor = done[-1].end if done else s.since
    legs, departures, in_use_first = _legs(s, anchor, float(thr["exit_window_s"]),
                                           timedelta(seconds=float(thr["t_still_s"])))
    previous = legs[-1].arrival if legs else anchor
    after = lambda t: previous is None or clock.parse(t) > clock.parse(previous)
    unlocks = [k.t for k in departures if k.role == "lock" and after(k.t)]
    if unlocks:
        return unlocks[-1]
    others = [k.t for k in departures if k.role != "lock" and after(k.t)]
    others += [t for t in in_use_first if after(t)]
    return min(others, key=clock.parse) if others else None


def begun(s: Stream) -> list[str]:
    """The start of every trip that has begun by the stream's last line,
    complete or not, in order — and, for a per-cycle vehicle, the
    departure of a drive under way: a departure after the last arrival
    while the vehicle is reported running or in use (ADR-0048, point 1).
    A sampled vehicle's drive is a trip as soon as it moves. What
    :func:`periods.under_way` reads the stock no later than."""
    out = [x.start for x in derive(s)]
    if s.parameters().get("movement_reporting") == "per_cycle" and running_now(s):
        pending = _pending_departure(s)
        if pending is not None and (not out or clock.parse(pending) > clock.parse(out[-1])):
            out.append(pending)
    return out


def derive_from(base: Path, subject: Subject, *, since: str | None = None,
                until: str | None = None, completed_only: bool = False) -> list[Trip]:
    return derive(series.load(base, subject, since=since, until=until), completed_only=completed_only)


def to_dict(trip: Trip) -> dict:
    return asdict(trip)


# --- a trip's cost, at read time (ADR-0043) --------------------------------

#: The keys :func:`cost` adds to a trip line, each beside its ``_quality``.
COST_KEYS = ("fuel_cost_eur", "electricity_cost_eur", "cost_eur")


def _last_at(events: list[dict], t: str, priced) -> dict | None:
    """The last of ``events`` starting at or before ``t`` that ``priced``
    holds true for."""
    hi = clock.parse(t)
    before = [e for e in events if priced(e) and clock.parse(e["start"]) <= hi]
    return max(before, key=lambda e: clock.parse(e["start"]), default=None)


def _part(used: float | None, error: float | None, shown: bool, quality: str | None,
          price: float | None, price_quality: str | None) -> tuple[float | None, str]:
    """One energy's cost and its quality: a quantity within its error of
    zero costs 0, estimated, at any price (ADR-0059); otherwise unknown
    without a shown consumption (ADR-0026) or, for anything but zero,
    without a price."""
    if used is None:
        return None, INCOMPLETE
    if error is not None and abs(used) <= error:
        return 0.0, periods.weakest(quality, ESTIMATED if used else None)
    if not shown:
        return None, INCOMPLETE
    if used == 0:
        return 0.0, periods.weakest(quality)
    if price is None:
        return None, INCOMPLETE
    return round(used * price, 2) + 0.0, periods.weakest(quality, price_quality)


def cost(trip: dict, refuellings: list[dict], sessions: list[dict], parameters: dict) -> dict:
    """A trip's cost (ADR-0043, point 2): the fuel it consumed at the unit
    price of the last receipted refuelling at or before its start, the
    battery energy it consumed — grid-side, × the charging loss factor — at
    the price per grid-side kWh of the last priced charging session before
    it, and their sum. An energy the vehicle does not use is ``None`` with
    no quality and stays out of the sum; one within its error of zero costs
    0 (ADR-0059); one that is unknown makes the sum unknown. A battery that
    gained gives a negative electricity cost."""
    start = trip["start"]
    out: dict = {}
    parts = []
    if parameters.get("fuel"):
        bought = _last_at(refuellings, start, lambda e: e.get("confirmation") == periods.RECEIPT
                          and e.get("unit_price") is not None)
        out["fuel_cost_eur"], out["fuel_cost_eur_quality"] = _part(
            trip.get("fuel_consumed_l"), trip.get("fuel_consumed_error_l"),
            trip.get("fuel_l_per_100km") is not None, trip.get("fuel_consumed_quality"),
            bought["unit_price"] if bought else None, periods.RECEIPT)
        parts.append("fuel_cost_eur")
    else:
        out["fuel_cost_eur"] = out["fuel_cost_eur_quality"] = None
    if parameters.get("battery_net_kwh") is not None:
        session = _last_at(sessions, start, lambda e: e.get("cost_eur") is not None
                           and e.get("grid_kwh"))
        used, error = trip.get("battery_consumed_kwh"), trip.get("battery_consumed_error_kwh")
        loss = float(parameters.get("charging_loss_factor") or 1.0)
        if used is not None:
            used *= loss
        if error is not None:
            error *= loss
        out["electricity_cost_eur"], out["electricity_cost_eur_quality"] = _part(
            used, error, trip.get("battery_kwh_per_100km") is not None,
            periods.weakest(trip.get("battery_consumed_quality"), ESTIMATED),
            session["cost_eur"] / session["grid_kwh"] if session else None,
            session.get("cost_quality") if session else None)
        parts.append("electricity_cost_eur")
    else:
        out["electricity_cost_eur"] = out["electricity_cost_eur_quality"] = None
    values = [out[k] for k in parts]
    if not parts:
        out["cost_eur"], out["cost_eur_quality"] = None, None
    elif any(v is None for v in values):
        out["cost_eur"], out["cost_eur_quality"] = None, INCOMPLETE
    else:
        out["cost_eur"] = round(sum(values), 2) + 0.0
        out["cost_eur_quality"] = periods.weakest(*(out[k + "_quality"] for k in parts))
    return out


def with_costs(base: Path, subject: Subject, lines: list[dict]) -> list[dict]:
    """Trip lines with :func:`cost`'s keys added, from the receipts and
    sessions L1 holds now and the latest configuration's parameters; L1
    itself is not touched (ADR-0043, point 1)."""
    if not lines:
        return lines
    p = vconfig.parameters_of(l1.latest_config(base, subject))
    refuellings = list(l1.read(base, subject, "refuelling"))
    sessions = list(l1.read(base, subject, "charging"))
    return [{**line, **cost(line, refuellings, sessions, p)} for line in lines]


def _completed_dicts(base: Path, subject: Subject, since: str | None) -> list[dict]:
    return [to_dict(t) for t in derive_from(base, subject, since=since, completed_only=True)]


l1.DERIVATIONS["trip"] = _completed_dicts
l1.STALE["trip"] = late_at_arrival
