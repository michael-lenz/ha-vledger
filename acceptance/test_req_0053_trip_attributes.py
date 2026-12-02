# SPDX-License-Identifier: BSD-3-Clause
"""REQ-0053, as a user meets it: a trip has its start and end time, its start
and destination position, its start and destination zone, its distance, its
waypoints (all positions during the trip), and its mean outside temperature
where the role is assigned; read, it also has its cost — fuel, electricity
and their sum, each with its quality — at the last prices known at its start,
computed when it is read and never stored.

Derived from the requirement, from ADR-0043 which it cites (point 1: the cost
is computed when a trip is read, never stored in L1, and a late receipt
changes the answer the next time it is asked; point 2: fuel is the litres at
the unit price of the last refuelling with a receipt starting at or before
the trip's start, electricity the battery's energy × the charging loss factor
× the grid price of the last priced charging session before the start,
``estimated`` at best, and the sum is unknown with a part, unless the other
part is the only energy the vehicle has), and from the user documentation:

- the user guide's *The derivations*: every trip carries "the positions and
  zones at both ends, every fix in between, the mean outside temperature";
  "Printed, a trip also carries its cost, ``cost_eur``, priced from the
  receipts the vehicle's L1 holds now; ``--write`` stores none"; the
  qualities ``fuel_cost_eur_quality``, ``electricity_cost_eur_quality`` and
  ``cost_eur_quality`` "where the trip is printed";
- its *Receipts*: ``vledger receipt add`` with ``--anchor``, and a receipt
  that meets no event within the matching tolerance stands in L1 as an event
  of its own; its *Exports*: "A trip carries its cost, priced from the
  receipts as they are now";
- its *Writing*: the ``config`` line's roles (``outside_temperature``,
  ``fuel_level``, ``soc``) and parameters (``battery_net_kwh``,
  ``fuel_level_resolution_l``, ``soc_resolution_pct``,
  ``charging_loss_factor``);
- l1-format.md's *Trips*: the keys ``start_position``, ``end_position`` (the
  fixes at both ends: ``t``, ``latitude``, ``longitude``, ``accuracy_m``
  where known), ``start_zone``, ``end_zone`` ("the Home Assistant zones of
  those fixes"), ``waypoints`` ("every fix from the one before the start to
  the last, in the same shape"), ``distance_km``, ``outside_temperature_c``,
  and the cost keys a trip that is read carries; "A value that cannot be
  read is ``null``".

Each scenario is written with ``vledger l0`` as the integration writes a
stream, receipts with ``vledger receipt add``. The trip is read as
``vledger derive trips`` prints it and as L1 holds it after
``derive all --write``, and its cost as ``derive trips`` and
``export json`` give it. Nothing of ``vledger`` is imported: the command runs
in a process of its own."""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

pytestmark = [pytest.mark.req("REQ-0053")]

SRC = Path(__file__).resolve().parent.parent / "src"
VEHICLE = "t053"
DAY = datetime(2026, 10, 7, tzinfo=UTC)
T_STILL_S = 1800

HOME = (51.0000, 7.0000)
WORK = (51.1200, 7.1800)
ACCURACY_M = 12

ODOMETER = "sensor.odometer"
POSITION = "device_tracker.car"
FUEL = "sensor.fuel_level"
SOC = "sensor.soc"
OUTSIDE = "sensor.outside_temperature"

LOSS_FACTOR = 1.25
COST_KEYS = ("fuel_cost_eur", "fuel_cost_eur_quality", "electricity_cost_eur",
             "electricity_cost_eur_quality", "cost_eur", "cost_eur_quality")


def at(minutes: float) -> str:
    """A time of the scenario: minutes after midnight UTC on 7 October 2026."""
    return (DAY + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def instant(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


def vledger(base: Path, *argv: str) -> str:
    """``vledger <argv>`` in its own process, on the data directory ``base``."""
    environ = {k: v for k, v in os.environ.items() if k != "VLEDGER_BASE"}
    environ["PYTHONPATH"] = os.pathsep.join(
        [str(SRC), *(e for e in environ.get("PYTHONPATH", "").split(os.pathsep) if e)])
    p = subprocess.run([sys.executable, "-m", "vledger.cli", *argv, "--base", str(base)],
                       check=False, capture_output=True, text=True, env=environ, cwd=base)
    assert p.returncode == 0, (argv, p.returncode, p.stdout, p.stderr)
    return p.stdout


def jsonl(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def along(i: int) -> tuple[float, float]:
    """The ``i``-th of six steps from home to work."""
    return (round(HOME[0] + (WORK[0] - HOME[0]) * i / 6, 6),
            round(HOME[1] + (WORK[1] - HOME[1]) * i / 6, 6))


# The drive: parked at home since before capture began; at 01:00 the odometer
# moves first, then every five minutes the odometer and a fix, until the car
# stands at work at 01:30 and stays there. The fuel level falls from 40 L to
# 30 L, the state of charge (where the vehicle has one) from 80 % to 60 %, the
# outside temperature (where assigned) reads 10, 12 and 14 °C.
FIRST_MOVE, ARRIVAL = 60, 90
ODOMETER_AT = {60: 1005, 65: 1010, 70: 1015, 75: 1020, 80: 1025, 85: 1030, 90: 1035}
FIXES_AT = {65: along(1), 70: along(2), 75: along(3), 80: along(4), 85: along(5), 90: WORK}
FUEL_AT = {70: "37", 80: "33", 90: "30"}
SOC_AT = {70: "73", 80: "67", 90: "60"}
OUTSIDE_AT = {70: "12", 80: "14"}


class Car:
    """A vehicle's stream, written line by line at minutes after midnight."""

    def __init__(self, base: Path, *, outside: bool, battery: bool):
        self.base = base
        self.outside = outside
        self.battery = battery

    def _state(self, minutes: float, role: str, entity: str, value: str,
               unit: str | None = None, where=None) -> None:
        argv = ["l0", "state", "--vehicle", VEHICLE, "--t", at(minutes), "--role", role,
                "--entity", entity, "--state", value]
        if unit:
            argv += ["--unit", unit]
        if where:
            argv += ["--attr", f"latitude={where[0]}", "--attr", f"longitude={where[1]}",
                     "--attr", f"gps_accuracy={ACCURACY_M}"]
        vledger(self.base, *argv)

    def drive(self) -> "Car":
        since = at(-10)
        snapshot = [
            {"role": "odometer", "entity": ODOMETER, "state": "1000", "unit": "km",
             "since": since},
            {"role": "position", "entity": POSITION, "state": "home", "since": since,
             "attrs": {"latitude": HOME[0], "longitude": HOME[1],
                       "gps_accuracy": ACCURACY_M}},
            {"role": "fuel_level", "entity": FUEL, "state": "40", "unit": "L",
             "since": since},
        ]
        roles = {"odometer": {"entity": ODOMETER}, "position": {"entity": POSITION},
                 "fuel_level": {"entity": FUEL}}
        parameters = {"fuel": "petrol", "tank_capacity_l": 50,
                      "fuel_level_resolution_l": 0.5}
        if self.battery:
            snapshot.append({"role": "soc", "entity": SOC, "state": "80", "unit": "%",
                             "since": since})
            roles["soc"] = {"entity": SOC}
            parameters |= {"battery_net_kwh": 10, "soc_resolution_pct": 1,
                           "charging_loss_factor": LOSS_FACTOR}
        if self.outside:
            snapshot.append({"role": "outside_temperature", "entity": OUTSIDE,
                             "state": "10", "unit": "°C", "since": since})
            roles["outside_temperature"] = {"entity": OUTSIDE}
        config = {"name": "Trip car", "roles": roles, "parameters": parameters,
                  "thresholds": {"t_still_s": T_STILL_S, "heartbeat_s": 3600},
                  "time_zone": "Europe/Berlin"}
        vledger(self.base, "l0", "start", "--vehicle", VEHICLE, "--t", at(0),
                "--homeassistant", "2026.10.1", "--snapshot", json.dumps(snapshot))
        vledger(self.base, "l0", "config", "--vehicle", VEHICLE, "--t", at(0),
                "--config", json.dumps(config))
        for m in range(FIRST_MOVE, ARRIVAL + 1, 5):
            self._state(m, "odometer", ODOMETER, str(ODOMETER_AT[m]), "km")
            if m in FIXES_AT:
                zone = "work" if m == ARRIVAL else "not_home"
                self._state(m, "position", POSITION, zone, where=FIXES_AT[m])
            if m in FUEL_AT:
                self._state(m, "fuel_level", FUEL, FUEL_AT[m], "L")
            if self.battery and m in SOC_AT:
                self._state(m, "soc", SOC, SOC_AT[m], "%")
            if self.outside and m in OUTSIDE_AT:
                self._state(m, "outside_temperature", OUTSIDE, OUTSIDE_AT[m], "°C")
        # Parked at work: the standstill elapses by the heartbeats until 04:00.
        for m in range(120, 241, 30):
            vledger(self.base, "l0", "heartbeat", "--vehicle", VEHICLE, "--t", at(m),
                    "--lines", "0")
        return self

    def refuelling_receipt(self, minutes: float, unit_price: float) -> None:
        vledger(self.base, "receipt", "add", "refuelling", "--vehicle", VEHICLE,
                "--anchor", at(minutes), "--quantity-l", "20", "--unit-price",
                str(unit_price), "--full")

    def charging_receipt(self, minutes: float, kwh: float, total: float) -> None:
        vledger(self.base, "receipt", "add", "charging", "--vehicle", VEHICLE,
                "--anchor", at(minutes), "--energy-kwh", str(kwh), "--total-price", str(total))

    def write(self) -> None:
        vledger(self.base, "derive", "all", "--vehicle", VEHICLE, "--write")

    def derived(self) -> list[dict]:
        return jsonl(vledger(self.base, "derive", "trips", "--vehicle", VEHICLE))

    def stored(self) -> list[dict]:
        """The lines of ``l1/trips.jsonl`` as they lie on disk."""
        files = list(self.base.glob("vehicle-*/l1/trips.jsonl"))
        assert len(files) == 1, files
        return jsonl(files[0].read_text())

    def l1(self) -> list[dict]:
        return jsonl(vledger(self.base, "l1", "read", "--vehicle", VEHICLE, "--kind", "trip"))

    def exported(self) -> list[dict]:
        return json.loads(vledger(self.base, "export", "json", "--vehicle", VEHICLE,
                                  "--kind", "trip"))


def the_trip(trips: list[dict]) -> dict:
    assert len(trips) == 1, trips
    return trips[0]


def place(fix: dict) -> tuple[float, float]:
    return (fix["latitude"], fix["longitude"])


# --- What a trip has ---------------------------------------------------------

@pytest.fixture(scope="module")
def drive(tmp_path_factory) -> Car:
    car = Car(tmp_path_factory.mktemp("req0053-drive"), outside=True, battery=False)
    car.drive()
    car.write()
    return car


def readings(car: Car) -> list[tuple[str, dict]]:
    return [("derive", the_trip(car.derived())), ("l1", the_trip(car.l1()))]


def test_a_trip_has_its_start_and_end_time(drive):
    for how, trip in readings(drive):
        assert instant(trip["start"]) == instant(at(FIRST_MOVE)), how
        assert instant(trip["end"]) == instant(at(ARRIVAL)), how


def test_a_trip_has_its_start_and_destination_position(drive):
    for how, trip in readings(drive):
        start, end = trip["start_position"], trip["end_position"]
        assert place(start) == pytest.approx(HOME), how
        assert place(end) == pytest.approx(WORK), how
        assert instant(end["t"]) == instant(at(ARRIVAL)), how
        assert instant(start["t"]) <= instant(at(FIRST_MOVE)), how
        assert start["accuracy_m"] == pytest.approx(ACCURACY_M), how
        assert end["accuracy_m"] == pytest.approx(ACCURACY_M), how


def test_a_trip_has_its_start_and_destination_zone(drive):
    for how, trip in readings(drive):
        assert trip["start_zone"] == "home", how
        assert trip["end_zone"] == "work", how


def test_a_trip_has_its_distance(drive):
    for how, trip in readings(drive):
        assert trip["distance_km"] == pytest.approx(35), how
        assert trip["distance_source"] == "odometer", how
        assert trip["distance_quality"] == "measured", how


def test_a_trip_has_every_position_during_it_as_its_waypoints(drive):
    """Every fix from the one before the start — home — to the last, at work,
    in order, each in the shape of a position."""
    for how, trip in readings(drive):
        waypoints = trip["waypoints"]
        # pytest.approx compares flat sequences only, so the pairs are
        # compared coordinate by coordinate, in order.
        assert [c for w in waypoints for c in place(w)] == pytest.approx(
            [c for p in (HOME, *FIXES_AT.values()) for c in p]), how
        assert [instant(w["t"]) for w in waypoints[1:]] == [
            instant(at(m)) for m in FIXES_AT], how
        assert instant(waypoints[0]["t"]) <= instant(at(FIRST_MOVE)), how
        assert all(w["accuracy_m"] == pytest.approx(ACCURACY_M) for w in waypoints), how


def test_a_trip_has_its_mean_outside_temperature_where_the_role_is_assigned(drive):
    """10 °C from before the start, 12 °C from 01:10, 14 °C from 01:20 to the
    end at 01:30: a mean of about 12 °C, however it is weighted."""
    for how, trip in readings(drive):
        assert trip["outside_temperature_c"] == pytest.approx(12, abs=1), how


def test_a_trip_without_the_outside_temperature_role_has_none(tmp_path):
    car = Car(tmp_path, outside=False, battery=False).drive()
    car.write()
    for how, trip in readings(car):
        assert trip.get("outside_temperature_c") is None, how
        assert trip["distance_km"] == pytest.approx(35), how


# --- Its cost, read ----------------------------------------------------------

def assert_fuel_cost(trip: dict, unit_price: float, how: str) -> None:
    litres = trip["fuel_consumed_l"]
    assert litres == pytest.approx(10, abs=2), how
    assert trip["fuel_cost_eur"] == pytest.approx(litres * unit_price, abs=0.01), how
    assert trip["fuel_cost_eur_quality"], how


def test_a_trip_read_costs_its_fuel_at_the_last_price_known_at_its_start(tmp_path):
    """A receipt at 00:20 for 1.80 a litre, one at 01:40 for 2.50: the trip,
    started at 01:00, is priced at 1.80. The vehicle has no other energy than
    its fuel, so the sum is the fuel's."""
    car = Car(tmp_path, outside=False, battery=False).drive()
    car.refuelling_receipt(20, 1.80)
    car.refuelling_receipt(ARRIVAL + 10, 2.50)
    car.write()
    for how, trip in [("derive", the_trip(car.derived())),
                      ("export", the_trip(car.exported()))]:
        assert_fuel_cost(trip, 1.80, how)
        assert trip["cost_eur"] == pytest.approx(trip["fuel_cost_eur"], abs=0.01), how
        assert trip["cost_eur_quality"], how


def test_a_trip_cost_is_never_stored(tmp_path):
    car = Car(tmp_path, outside=False, battery=False).drive()
    car.refuelling_receipt(20, 1.80)
    car.write()
    stored = the_trip(car.stored())
    assert not set(COST_KEYS) & set(stored), stored
    assert the_trip(car.derived())["fuel_cost_eur"] is not None


def test_a_receipt_entered_later_prices_the_trip_the_next_time_it_is_read(tmp_path):
    """Without a price before its start a trip's fuel cost, and its sum, is
    unknown; a receipt entered afterwards for a refuelling before the start
    prices it the next time it is read, and the stored trip is as it was."""
    car = Car(tmp_path, outside=False, battery=False).drive()
    car.write()
    before = the_trip(car.stored())
    unpriced = the_trip(car.derived())
    assert unpriced["fuel_cost_eur"] is None
    assert unpriced["cost_eur"] is None

    car.refuelling_receipt(20, 1.80)
    car.write()
    assert the_trip(car.stored()) == before
    priced = the_trip(car.derived())
    assert_fuel_cost(priced, 1.80, "derive")
    assert priced["cost_eur"] == pytest.approx(priced["fuel_cost_eur"], abs=0.01)


def test_a_trip_read_costs_its_electricity_and_the_sum_of_both(tmp_path):
    """A vehicle with fuel and a battery: a charge at 00:30 billed 3.00 for
    10 kWh (0.30 a kWh), a refuelling at 00:20 at 1.80 a litre. The battery's
    energy costs that energy × the charging loss factor × 0.30, ``estimated``
    at best; the sum is both parts, as good as the weaker."""
    car = Car(tmp_path, outside=False, battery=True).drive()
    car.refuelling_receipt(20, 1.80)
    car.charging_receipt(30, 10, 3.00)
    car.write()
    for how, trip in [("derive", the_trip(car.derived())),
                      ("export", the_trip(car.exported()))]:
        assert_fuel_cost(trip, 1.80, how)
        kwh = trip["battery_consumed_kwh"]
        assert kwh == pytest.approx(2, abs=0.5), how
        assert trip["electricity_cost_eur"] == pytest.approx(
            kwh * LOSS_FACTOR * 0.30, abs=0.01), how
        assert trip["electricity_cost_eur_quality"] == "estimated", how
        assert trip["cost_eur"] == pytest.approx(
            trip["fuel_cost_eur"] + trip["electricity_cost_eur"], abs=0.01), how
        assert trip["cost_eur_quality"] == "estimated", how
