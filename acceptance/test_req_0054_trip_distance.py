# SPDX-License-Identifier: BSD-3-Clause
"""REQ-0054 with the ``vledger`` command: a trip's distance is taken, in this
order, from (1) the trip counter's difference, ``measured``, where the
counter rises monotonically within the trip and its difference lies within
one odometer step of the odometer's; (2) the odometer's difference,
``measured``; (3) the monotone trip counter alone; (4) the sum of the
straight lines between the waypoints, ``estimated``, a lower bound.

Derived from the requirement ("Distance is determined in this order of
precedence: (1) trip counter difference (`measured`) where the counter rises
monotonically within the trip — a falling value is a reset … — and its
difference lies within one odometer step (the place of the odometer's finest
decimal) of the odometer difference; (2) odometer difference (`measured`);
(3) the monotone trip counter alone; (4) sum of straight-line distances
between waypoints (`estimated`, a lower bound)"), its note of 2026-12-01
(ADR-0077 point 4, which narrows (2) for a vehicle that reports once per
driving cycle alone), and from the user documentation:

- the user guide's *The derivations*: "Every trip carries its distance with
  its source and quality, `distance_source` and `distance_quality`
  (`odometer` measured, `trip_counter` measured, `waypoints` estimated)";
- l1-format.md's *Trips*: ``distance_km``, the trip's distance, and
  ``waypoints``, "every fix from the one before the start to the last";
- the glossary's *Waypoint*: "A position recorded during a trip, plus the one
  the vehicle stood at before it moved", and *Trip computer*: the trip
  counter is the role ``trip_distance``;
- the user guide's *Writing*: the roles ``odometer``, ``position`` and
  ``trip_distance``, one movement role required, ``movement_reporting``
  ``sampled`` by default; and *The atoms*: ``vledger calc distance``,
  the great-circle distance in km between two positions.

Every vehicle here samples while driving, the default, so the per-cycle
narrowing of (2) does not apply to it. The odometer step is kept where the
requirement's wording ("the place of the odometer's finest decimal") and
ADR-0077 point 1's ("the smallest non-zero difference between two
consecutive odometer samples") agree, since which one holds is open
(ISSUE-0196, ADR-0082): an odometer in whole kilometres moves by 1 km between
some two consecutive samples, one in tenths by 0.1 km. A counter's
difference is set well inside or well outside that step, never at its edge.

Each stream is written with the verbs of the user guide's *Writing*: the car
parked from 04:00 UTC, one drive of moving samples every five minutes from
06:00 to 06:50, and a heartbeat three hours on, so the standstill after it
has long elapsed. Its trip is read with ``vledger derive trips``. Nothing of
``vledger`` is imported: the command runs in a process of its own."""

import json
import os
import pathlib
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest

pytestmark = [pytest.mark.req("REQ-0054")]

SRC = pathlib.Path(__file__).resolve().parent.parent / "src"
T0 = datetime(2026, 10, 5, 6, 0, tzinfo=UTC)
HOME = (51.0000, 7.0000)
ENTITY = {"odometer": "sensor.car_odometer", "position": "device_tracker.car",
          "trip_distance": "sensor.car_trip"}
DRIVE = list(range(0, 51, 5))        # eleven moving samples, 06:00 to 06:50
PARKED, LATER = -120, 240
SAMPLES = len(DRIVE) + 1             # a role's values: the one parked, then one a moving sample


def vledger(base, *argv):
    """``vledger <argv> --base <base>`` in a process of its own; ``base``
    ``None`` for a verb that reads no stream."""
    env = {k: v for k, v in os.environ.items() if k != "VLEDGER_BASE"}
    env["PYTHONPATH"] = os.pathsep.join(
        [str(SRC), *(e for e in env.get("PYTHONPATH", "").split(os.pathsep) if e)])
    tail = [] if base is None else ["--base", str(base)]
    p = subprocess.run([sys.executable, "-m", "vledger.cli", *argv, *tail],
                       check=False, capture_output=True, text=True, env=env)
    assert p.returncode == 0, (argv, p.returncode, p.stdout, p.stderr)
    return p.stdout


def iso(minutes):
    return (T0 + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def fix(i):
    """The i-th position of the drive, i = 0 the one parked at home: a
    little north-east each time, about a kilometre a step."""
    return HOME[0] + 0.005 * i, HOME[1] + 0.012 * i


def drive(base, *, odometer=None, counter=None, position=False, vehicle="d054"):
    """One vehicle's stream and its one trip.

    ``odometer`` and ``counter`` are the role's values as strings, the first
    the one parked before the drive, then one for each moving sample in
    :data:`DRIVE`; ``None`` leaves the role unassigned. ``position`` assigns
    the device tracker, a fix at every moving sample, ``fix(0)`` parked."""
    roles = {}
    if odometer is not None:
        roles["odometer"] = ("km", odometer)
    if counter is not None:
        roles["trip_distance"] = ("km", counter)
    for values in (odometer, counter):
        assert values is None or len(values) == SAMPLES

    since = iso(PARKED - 10)
    snapshot = [{"role": r, "entity": ENTITY[r], "state": v[0], "unit": u, "since": since}
                for r, (u, v) in roles.items()]
    if position:
        lat, lon = fix(0)
        snapshot.append({"role": "position", "entity": ENTITY["position"], "state": "home",
                         "since": since,
                         "attrs": {"latitude": lat, "longitude": lon, "gps_accuracy": 0}})
    config = {"name": f"Car {vehicle}",
              "roles": {r: {"entity": ENTITY[r]} for r in [*roles, *(["position"] if position else [])]},
              "thresholds": {"heartbeat_s": 3600}}

    def write(verb, minutes, *argv):
        vledger(base, "l0", verb, "--vehicle", vehicle, "--t", iso(minutes), *argv)

    write("start", PARKED, "--homeassistant", "2026.10.1", "--snapshot", json.dumps(snapshot))
    write("config", PARKED, "--config", json.dumps(config))
    for i, minutes in enumerate(DRIVE, start=1):
        for role, (unit, values) in roles.items():
            write("state", minutes, "--role", role, "--entity", ENTITY[role],
                  "--state", values[i], "--unit", unit)
        if position:
            lat, lon = fix(i)
            write("state", minutes, "--role", "position", "--entity", ENTITY["position"],
                  "--state", "not_home", "--attr", f"latitude={lat}",
                  "--attr", f"longitude={lon}", "--attr", "gps_accuracy=0")
    write("heartbeat", LATER, "--lines", "0")

    out = vledger(base, "derive", "trips", "--vehicle", vehicle)
    trips = [json.loads(x) for x in out.splitlines() if x.strip()]
    assert len(trips) == 1, trips
    return trips[0]


def rising(first, step, count=SAMPLES, places=2):
    """``count`` values from ``first``, each ``step`` above the one before."""
    return [f"{first + step * i:.{places}f}" for i in range(count)]


def difference(values):
    """The role's difference over the drive, as either of the two readings
    the documentation leaves open (ISSUE-0199): from the value
    parked before the trip, or from the trip's first moving sample, each to
    its last. A test accepts either, so that what it shows is the order of
    the sources, not where a difference begins."""
    last = float(values[-1])
    return last - float(values[0]), last - float(values[1])


def is_difference(km, values):
    return any(km == pytest.approx(d, abs=0.005) for d in difference(values))


def source(trip):
    return trip["distance_source"], trip["distance_quality"]


# An integer odometer moving a kilometre at every sample: 11 km over the drive
# from the parked value, 10 from the first moving sample. The figures in the
# tests' texts are from the parked value; the other reading is a kilometre's
# sampling interval shorter on both sides alike.
ODOMETER = rising(1000, 1, places=0)


@pytest.fixture
def base(tmp_path):
    b = tmp_path / "vledger"
    b.mkdir()
    return b


def test_a_monotone_counter_within_an_odometer_step_gives_the_distance(base):
    """(1): the counter rises 10.78 km while the integer odometer moves 11
    (9.8 and 10 from the first moving sample) — within one step, a
    kilometre, of each other. The counter is the finer
    instrument, and its difference is the trip's distance, ``measured``."""
    trip = drive(base, odometer=ODOMETER, counter=rising(0, 0.98), position=True)
    assert source(trip) == ("trip_counter", "measured")
    assert is_difference(trip["distance_km"], rising(0, 0.98)), trip["distance_km"]


def test_a_counter_further_than_an_odometer_step_gives_way_to_the_odometer(base):
    """(2): the counter rises 6.6 km while the odometer moves 11, more than a
    step apart: the odometer's difference is the distance, ``measured``."""
    trip = drive(base, odometer=ODOMETER, counter=rising(0, 0.6), position=True)
    assert source(trip) == ("odometer", "measured")
    assert is_difference(trip["distance_km"], ODOMETER), trip["distance_km"]


def test_a_counter_that_falls_within_the_trip_gives_way_to_the_odometer(base):
    """(1) asks for a counter that rises monotonically: one reset halfway,
    from 5.0 back to 0.4, makes it fail even though the two runs it reports
    add up to 10.4 km, within a step of the odometer's 11. The odometer's
    difference is the distance."""
    counter = rising(0, 1.0, count=6) + rising(0.4, 1.0, count=6)
    trip = drive(base, odometer=ODOMETER, counter=counter, position=True)
    assert source(trip) == ("odometer", "measured")
    assert is_difference(trip["distance_km"], ODOMETER), trip["distance_km"]


def test_the_odometer_step_is_its_finest_decimal(base):
    """An odometer that reports tenths has a step of 0.1 km, not a whole
    kilometre: a counter 11.55 km against its 11.0 (10.5 against 10.9 from
    the first moving sample), less than a kilometre off yet more than a
    tenth, is outside the step, and the odometer's difference is the distance."""
    odometer = ["1000.0", "1000.1", "1000.2", *rising(1001.4, 1.2, count=9, places=1)]
    assert odometer[-1] == "1011.0"
    trip = drive(base, odometer=odometer, counter=rising(0, 1.05), position=True)
    assert source(trip) == ("odometer", "measured")
    assert is_difference(trip["distance_km"], odometer), trip["distance_km"]


def test_the_odometer_alone_gives_the_distance(base):
    """(2) without a counter: the odometer's difference, ``measured``, ahead
    of the waypoints."""
    trip = drive(base, odometer=ODOMETER, position=True)
    assert source(trip) == ("odometer", "measured")
    assert is_difference(trip["distance_km"], ODOMETER), trip["distance_km"]


def test_a_monotone_counter_alone_gives_the_distance(base):
    """(3): without an odometer the monotone counter's difference is the
    distance, ahead of the waypoints."""
    trip = drive(base, counter=rising(0, 0.98), position=True)
    assert source(trip) == ("trip_counter", "measured")
    assert is_difference(trip["distance_km"], rising(0, 0.98)), trip["distance_km"]


def test_a_counter_alone_that_is_not_monotone_gives_way_to_the_waypoints(base):
    """(3) asks for the monotone counter: one that falls within the trip,
    with no odometer beside it, is passed over, and the waypoints give the
    distance, ``estimated``."""
    counter = rising(0, 1.0, count=6) + rising(0.4, 1.0, count=6)
    trip = drive(base, counter=counter, position=True)
    assert source(trip) == ("waypoints", "estimated")


def straight_lines():
    """The sum of the great-circle distances between consecutive fixes of the
    drive, the one parked at home first, as ``vledger calc distance`` gives
    each."""
    total = 0.0
    for i in range(len(DRIVE)):
        out = vledger(None, "calc", "distance", *map(str, (*fix(i), *fix(i + 1))))
        total += float(out.split()[0])
    return total


def test_positions_alone_give_the_straight_lines_between_the_waypoints(base):
    """(4): with neither odometer nor counter, the distance is the sum of the
    straight lines between the waypoints — the fix the car stood at before
    it moved, and every fix of the drive — ``estimated``."""
    trip = drive(base, position=True)
    assert source(trip) == ("waypoints", "estimated")
    assert trip["distance_km"] == pytest.approx(straight_lines(), rel=0.01)


def test_the_straight_lines_are_a_lower_bound_under_the_measure(base):
    """(4) is a lower bound: a drive that wanders between its fixes has its
    straight lines under the odometer's measure, and with the odometer
    assigned the measure is the distance, not the straight lines."""
    wandering = rising(1000, 2, places=0)          # 22 km driven over ~11 km of chords
    measured = drive(base, odometer=wandering, position=True, vehicle="a054")
    estimated = drive(base, position=True, vehicle="b054")
    assert source(measured) == ("odometer", "measured")
    assert is_difference(measured["distance_km"], wandering), measured["distance_km"]
    assert estimated["distance_km"] < measured["distance_km"]
