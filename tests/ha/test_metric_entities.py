# SPDX-License-Identifier: BSD-3-Clause
"""The metric entities (ADR-0018): the current month, year and rolling
period's metrics and the lifetime counters — shown as periods.jsonl holds
them, read back with the library."""

import json
from pathlib import Path

from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from test_l1writer import KM, T0, _drive, _standstill
from test_receipt_entry import _settle, _setup

from vledger import l1, periods
from vledger.layout import Subject

V = Subject("vehicle", "a7c1")
ROOT = Path(__file__).resolve().parents[2] / "custom_components/vledger"

MONTH_START, YEAR_START = "2026-09-30T22:00:00.000Z", "2025-12-31T23:00:00.000Z"


def line(period, start, end, **metrics):
    """A period line as periods.jsonl holds it: every metric, null unless given."""
    out = {"kind": "period", "subject": V.id, "start": start, "end": end, "quality": "measured",
           "version": "x", "period": period, "open": period != "lifetime"}
    for key in periods.METRICS:
        out[key] = metrics.get(key)
        out[key + "_quality"] = "measured" if metrics.get(key) is not None else None
    out.update(fuel_level_corrected=True, soc_corrected=False, gaps=1)
    return out


def _state(hass, entity_id):
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return state


async def _enable(hass, entry, *entity_ids):
    """Enable entities registered disabled, and reload so they are added."""
    registry = er.async_get(hass)
    for entity_id in entity_ids:
        registry.async_update_entity(entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await _settle(hass, entry)


def _metric_ids(hass, prefix):
    registry = er.async_get(hass)
    return {e.unique_id.removeprefix(prefix): e for e in registry.entities.values()
            if e.platform == "vledger" and e.unique_id.startswith(prefix)}


async def test_which_metric_entities_a_vehicle_gets(hass, vehicle_entry, phev_entry, chargepoint_entry,
                                                    petrol_entry):
    from custom_components.vledger.sensor import METRICS, PERIODS

    await _setup(hass, vehicle_entry, phev_entry, chargepoint_entry, petrol_entry)
    petrol = {"distance_km", "eur_per_100km", "fuel_purchased_l", "fuel_consumed_l",
              "fuel_cost_eur", "tank_fills"}
    # Neither a soc nor a charging_state role, nor a capacity: nothing electric.
    polo = _metric_ids(hass, "d4f5_")
    assert {k for k in polo if k.endswith("_month")} == {f"{m}_month" for m in petrol}
    assert {"tank_fills_total", "fuel_consumption", "distance_km_total", "fuel_consumed_l_total",
            "fuel_l_per_100km_total"} <= set(polo)
    assert "charge_cycles_total" not in polo and "grid_kwh_month" not in polo
    assert "grid_kwh_total" not in polo and "battery_kwh_per_100km_total" not in polo
    # A charging_state role without a capacity: electricity, but nothing of
    # the battery side (ADR-0080, points 1 and 2).
    volvo = _metric_ids(hass, "a7c1_")
    electric = {"grid_kwh", "electricity_cost_eur", "grid_kwh_per_100km", "charge_cycles",
                "fuel_eur_per_100km", "electricity_eur_per_100km"}
    assert {k for k in volvo if k.endswith("_month")} == {f"{m}_month" for m in petrol | electric}
    assert {"charge_cycles_total", "grid_kwh_total", "grid_kwh_per_100km_total"} <= set(volvo)
    assert not {"battery_kwh_total", "battery_kwh_per_100km_total"} & set(volvo)
    golf = _metric_ids(hass, "b8d2_")
    assert {k for k in golf if k.endswith(PERIODS)} == {f"{m.key}_{p}" for m in METRICS for p in PERIODS}
    assert {"charge_cycles_total", "tank_fills_total", "fuel_consumption", "distance_km_total",
            "fuel_consumed_l_total", "grid_kwh_total", "battery_kwh_total",
            "grid_kwh_per_100km_total", "battery_kwh_per_100km_total", "fuel_l_per_100km_total"} <= set(golf)
    assert all(e.disabled_by is None for k, e in golf.items() if k.endswith("_total"))
    assert not _metric_ids(hass, "c9e3_distance")
    # The month enabled, the year and the rolling period registered disabled.
    assert all(e.disabled_by is None for k, e in golf.items() if k.endswith("_month"))
    assert all(e.disabled_by is er.RegistryEntryDisabler.INTEGRATION
               for k, e in golf.items() if k.endswith(("_year", "_rolling")))
    # Capture has just begun: a month with nothing in it yet.
    assert _state(hass, "sensor.golf_distance_this_month").state == "0"
    assert float(_state(hass, "sensor.golf_charge_cycles_in_total").state) == 0


async def test_sums_restart_with_their_period(hass, phev_entry, period_lines):
    hass.config.currency = "CHF"
    period_lines += [
        line("month", MONTH_START, "2026-10-31T23:00:00.000Z", distance_km=412.5, fuel_cost_eur=61.2,
             grid_kwh=33.1, grid_kwh_per_100km=18.25, electric_energy_share=0.4321),
        line("year", YEAR_START, "2026-12-31T23:00:00.000Z", distance_km=9120.0),
        line("rolling", "2026-09-09T10:00:00.000Z", "2026-10-09T10:00:00.000Z", distance_km=380.0),
        line("lifetime", "2026-07-01T08:00:00.000Z", "2026-10-09T10:00:00.000Z", charge_cycles=112.5),
    ]
    await _setup(hass, phev_entry)
    await _enable(hass, phev_entry, "sensor.golf_distance_this_year",
                  "sensor.golf_distance_in_the_rolling_period")

    s = _state(hass, "sensor.golf_distance_this_month")
    assert float(s.state) == 412.5 and s.attributes["unit_of_measurement"] == "km"
    assert s.attributes["device_class"] == "distance" and s.attributes["state_class"] == "total"
    assert dt_util.parse_datetime(s.attributes["last_reset"]) == dt_util.parse_datetime(MONTH_START)
    assert {k: s.attributes[k] for k in ("start", "end", "open", "gaps", "state_quality")} == {
        "start": MONTH_START, "end": "2026-10-31T23:00:00.000Z", "open": True, "gaps": 1,
        "state_quality": "measured"}
    assert "soc_corrected" not in s.attributes            # a metric of every vehicle

    s = _state(hass, "sensor.golf_distance_this_year")
    assert float(s.state) == 9120.0 and s.attributes["state_class"] == "total"
    assert dt_util.parse_datetime(s.attributes["last_reset"]) == dt_util.parse_datetime(YEAR_START)
    # A sliding window is no running sum: no statistics of the wrong kind.
    s = _state(hass, "sensor.golf_distance_in_the_rolling_period")
    assert float(s.state) == 380.0 and "state_class" not in s.attributes
    assert "last_reset" not in s.attributes

    s = _state(hass, "sensor.golf_fuel_cost_this_month")
    assert float(s.state) == 61.2 and s.attributes["unit_of_measurement"] == "CHF"
    assert s.attributes["device_class"] == "monetary" and s.attributes["fuel_level_corrected"] is True
    s = _state(hass, "sensor.golf_grid_energy_this_month")
    assert s.attributes["device_class"] == "energy" and s.attributes["soc_corrected"] is False
    s = _state(hass, "sensor.golf_grid_energy_per_100_km_this_month")
    assert float(s.state) == 18.25 and s.attributes["unit_of_measurement"] == "kWh/100km"
    assert s.attributes["state_class"] == "measurement"
    assert s.attributes["device_class"] == "energy_distance"             # ADR-0032
    assert "last_reset" not in s.attributes
    s = _state(hass, "sensor.golf_cost_per_100_km_this_month")
    assert s.state == "unknown" and s.attributes["unit_of_measurement"] == "CHF/100km"
    assert s.attributes["state_quality"] is None
    s = _state(hass, "sensor.golf_electric_energy_share_this_month")
    assert float(s.state) == 43.21 and s.attributes["unit_of_measurement"] == "%"

    # total, never total_increasing: a rebuild may lower a counter.
    s = _state(hass, "sensor.golf_charge_cycles_in_total")
    assert float(s.state) == 112.5 and s.attributes["state_class"] == "total"
    assert "last_reset" not in s.attributes and "unit_of_measurement" not in s.attributes

    # A new month: the sum starts again, and says when.
    period_lines[0] = line("month", "2026-10-31T23:00:00.000Z", "2026-11-30T23:00:00.000Z",
                           distance_km=3.0)
    await hass.async_add_executor_job(l1.write_periods, Path(phev_entry.options["base_path"]),
                                      Subject("vehicle", "b8d2"))
    await phev_entry.runtime_data.view.async_refresh()
    s = _state(hass, "sensor.golf_distance_this_month")
    assert float(s.state) == 3.0
    assert s.attributes["last_reset"].startswith("2026-10-31T23:00:00")


async def test_the_consumption_and_its_interval(hass, vehicle_entry, period_lines):
    lifetime = line("lifetime", "2026-07-01T08:00:00.000Z", "2026-10-09T10:00:00.000Z", tank_fills=12.4)
    lifetime.update(consumption_l_per_100km=6.84, consumption_quality="receipt",
                    consumption_from="2026-09-01T10:00:00.000Z", consumption_to="2026-10-01T10:00:00.000Z",
                    consumption_receipts=3, consumption_error_pct=1.2)
    period_lines.append(lifetime)
    await _setup(hass, vehicle_entry)
    s = _state(hass, "sensor.volvo_fuel_per_100_km_in_total")
    assert float(s.state) == 6.84 and s.attributes["unit_of_measurement"] == "L/100km"
    assert s.attributes["state_class"] == "measurement" and s.attributes["state_quality"] == "receipt"
    assert s.attributes["consumption_receipts"] == 3 and s.attributes["consumption_error_pct"] == 1.2
    assert float(_state(hass, "sensor.volvo_tank_fills_in_total").state) == 12.4


async def test_an_unknown_consumption_says_why(hass, vehicle_entry, period_lines):
    """ADR-0081, point 3: while the tank-to-tank figure is unknown, the
    entity shows why as an attribute, each value translated."""
    lifetime = line("lifetime", "2026-07-01T08:00:00.000Z", "2026-10-09T10:00:00.000Z")
    lifetime.update(dict.fromkeys(periods.CONSUMPTION), consumption_missing="one_receipt")
    period_lines.append(lifetime)
    await _setup(hass, vehicle_entry)
    s = _state(hass, "sensor.volvo_fuel_per_100_km_in_total")
    assert s.state == "unknown" and s.attributes["consumption_missing"] == "one_receipt"
    period_lines[0] = dict(lifetime, consumption_l_per_100km=6.84, consumption_quality="receipt",
                           consumption_missing=None)
    await _rewrite(hass, vehicle_entry, "a7c1")
    s = _state(hass, "sensor.volvo_fuel_per_100_km_in_total")
    assert float(s.state) == 6.84 and s.attributes["consumption_missing"] is None
    for lang in ("strings.json", "translations/en.json", "translations/de.json"):
        named = json.loads((ROOT / lang).read_text())["entity"]["sensor"]["fuel_consumption"]
        states = named["state_attributes"]["consumption_missing"]["state"]
        assert set(states) == set(periods.MISSING) and all(states.values()), lang


async def test_fuel_per_100_km_on_the_whole_distance_beside_the_tank_to_tank_figure(
        hass, vehicle_entry, period_lines):
    """ADR-0070, point 3: the lifetime line's fuel per 100 km on the whole
    distance is an entity of its own, its quality, error and source named,
    and the tank-to-tank figure stays what it is."""
    lifetime = line("lifetime", "2026-07-01T08:00:00.000Z", "2026-10-09T10:00:00.000Z",
                    distance_km=9120.0, fuel_consumed_l=652.1)
    lifetime.update(fuel_l_per_100km=7.15, fuel_l_per_100km_quality="estimated",
                    fuel_l_per_100km_error_pct=0.2, fuel_consumed_source="fuel_level",
                    fuel_level_corrected=True, consumption_l_per_100km=6.84, consumption_quality="receipt")
    period_lines.append(lifetime)
    await _setup(hass, vehicle_entry)
    s = _state(hass, "sensor.volvo_fuel_per_100_km_over_the_whole_distance")
    assert float(s.state) == 7.15 and s.attributes["unit_of_measurement"] == "L/100km"
    assert s.attributes["state_class"] == "measurement" and "last_reset" not in s.attributes
    assert {k: s.attributes[k] for k in ("state_quality", "fuel_l_per_100km_error_pct",
                                         "fuel_consumed_source", "state_held")} == {
        "state_quality": "estimated", "fuel_l_per_100km_error_pct": 0.2,
        "fuel_consumed_source": "fuel_level", "state_held": False}
    assert float(_state(hass, "sensor.volvo_fuel_per_100_km_in_total").state) == 6.84
    # Within its error: no figure, and the tank-to-tank one does not stand in.
    period_lines[0] = dict(lifetime, fuel_l_per_100km=None, fuel_l_per_100km_quality=None,
                           fuel_l_per_100km_error_pct=None)
    await _rewrite(hass, vehicle_entry, "a7c1")
    assert _state(hass, "sensor.volvo_fuel_per_100_km_over_the_whole_distance").state == "unknown"


async def test_the_overall_consumption_and_totals_are_the_lifetime_lines(hass, phev_entry, period_lines):
    """ADR-0025, point 6: the electricity rates on the whole distance as
    levels, the sums as totals without a reset, like the counters."""
    lifetime = line("lifetime", "2026-07-01T08:00:00.000Z", "2026-10-09T10:00:00.000Z",
                    distance_km=9120.0, fuel_consumed_l=412.3, grid_kwh=1210.5, battery_kwh=1080.8,
                    grid_kwh_per_100km=13.27, battery_kwh_per_100km=11.85)
    lifetime["soc_corrected"] = True
    period_lines.append(lifetime)
    await _setup(hass, phev_entry)
    s = _state(hass, "sensor.golf_grid_energy_per_100_km_in_total")
    assert float(s.state) == 13.27 and s.attributes["unit_of_measurement"] == "kWh/100km"
    assert s.attributes["state_class"] == "measurement"
    assert s.attributes["device_class"] == "energy_distance"             # ADR-0032
    assert s.attributes["soc_corrected"] is True and s.attributes["state_quality"] == "measured"
    assert "last_reset" not in s.attributes
    s = _state(hass, "sensor.golf_battery_energy_per_100_km_in_total")
    assert float(s.state) == 11.85
    s = _state(hass, "sensor.golf_distance_in_total")
    assert float(s.state) == 9120.0 and s.attributes["device_class"] == "distance"
    assert s.attributes["state_class"] == "total" and "last_reset" not in s.attributes
    assert "soc_corrected" not in s.attributes
    s = _state(hass, "sensor.golf_fuel_consumed_in_total")
    assert float(s.state) == 412.3 and s.attributes["unit_of_measurement"] == "L"
    assert s.attributes["fuel_level_corrected"] is True
    s = _state(hass, "sensor.golf_grid_energy_in_total")
    assert float(s.state) == 1210.5 and s.attributes["device_class"] == "energy"
    assert float(_state(hass, "sensor.golf_battery_energy_consumed_in_total").state) == 1080.8
    assert {"start", "end", "gaps", "state_quality"} <= set(s.attributes)


async def test_a_renamed_metric_keeps_the_entity_id_it_was_registered_under(hass, phev_entry, period_lines):
    """ADR-0060: battery energy is named as consumed, and an installation
    from before keeps its entity ids and their history — the unique id and
    the translation key stay, only the name shown follows."""
    period_lines.append(line("lifetime", "2026-07-01T08:00:00.000Z", "2026-10-09T10:00:00.000Z",
                             battery_kwh=1080.8))
    phev_entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "sensor", "vledger", "b8d2_battery_kwh_total", config_entry=phev_entry,
        suggested_object_id="golf_battery_energy_in_total")
    assert await hass.config_entries.async_setup(phev_entry.entry_id)
    await _settle(hass, phev_entry)
    s = _state(hass, "sensor.golf_battery_energy_in_total")
    assert float(s.state) == 1080.8
    assert s.attributes["friendly_name"] == "Golf Battery energy consumed in total"
    assert hass.states.get("sensor.golf_battery_energy_consumed_in_total") is None


async def _rewrite(hass, entry, subject_id):
    await hass.async_add_executor_job(l1.write_periods, Path(entry.options["base_path"]),
                                      Subject("vehicle", subject_id))
    await entry.runtime_data.view.async_refresh()


async def test_a_metric_resting_on_a_missing_correction_holds_its_last_corrected_value(
        hass, phev_entry, period_lines):
    """ADR-0047: while the line lacks a correction the sensor's last value
    had, the sensor shows that value and says so; a metric resting on
    nothing follows the line."""
    corrected = line("month", MONTH_START, "2026-10-31T23:00:00.000Z", distance_km=60.0,
                     fuel_consumed_l=6.0, battery_kwh=2.0, eur_per_100km=18.815,
                     electric_energy_share=0.0361)
    corrected.update(fuel_level_corrected=True, soc_corrected=True)
    lifetime = line("lifetime", "2026-07-01T08:00:00.000Z", "2026-10-09T10:00:00.000Z",
                    fuel_consumed_l=412.3, battery_kwh=1080.8)
    lifetime.update(fuel_level_corrected=True, soc_corrected=True)
    period_lines += [corrected, lifetime]
    await _setup(hass, phev_entry)
    s = _state(hass, "sensor.golf_fuel_consumed_this_month")
    assert float(s.state) == 6.0 and s.attributes["state_held"] is False
    assert "state_held" not in _state(hass, "sensor.golf_distance_this_month").attributes

    # The correction went missing: what rests on it holds, the rest follows the line.
    period_lines[0] = dict(corrected, distance_km=61.0, fuel_consumed_l=23.0, battery_kwh=2.1,
                           eur_per_100km=68.583, electric_energy_share=0.0097,
                           fuel_level_corrected=False)
    period_lines[1] = dict(lifetime, fuel_consumed_l=429.3, fuel_level_corrected=False)
    await _rewrite(hass, phev_entry, "b8d2")
    s = _state(hass, "sensor.golf_fuel_consumed_this_month")
    assert float(s.state) == 6.0 and s.attributes["state_held"] is True
    assert s.attributes["fuel_level_corrected"] is False
    s = _state(hass, "sensor.golf_cost_per_100_km_this_month")
    assert float(s.state) == 18.815 and s.attributes["state_held"] is True
    s = _state(hass, "sensor.golf_electric_energy_share_this_month")
    assert float(s.state) == 3.61 and s.attributes["state_held"] is True
    s = _state(hass, "sensor.golf_battery_energy_consumed_this_month")
    assert float(s.state) == 2.1 and s.attributes["state_held"] is False    # the SoC still corrects it
    assert float(_state(hass, "sensor.golf_distance_this_month").state) == 61.0
    s = _state(hass, "sensor.golf_fuel_consumed_in_total")
    assert float(s.state) == 412.3 and s.attributes["state_held"] is True

    # Back: the line's value, and that is what is remembered now.
    period_lines[0] = dict(corrected, distance_km=61.0, fuel_consumed_l=7.0)
    period_lines[1] = dict(lifetime, fuel_consumed_l=413.3)
    await _rewrite(hass, phev_entry, "b8d2")
    s = _state(hass, "sensor.golf_fuel_consumed_this_month")
    assert float(s.state) == 7.0 and s.attributes["state_held"] is False
    assert float(_state(hass, "sensor.golf_fuel_consumed_in_total").state) == 413.3

    # A new month shows its own line from the start, correction or not.
    period_lines[0] = line("month", "2026-10-31T23:00:00.000Z", "2026-11-30T23:00:00.000Z",
                           fuel_consumed_l=1.0)
    period_lines[0]["fuel_level_corrected"] = False
    await _rewrite(hass, phev_entry, "b8d2")
    s = _state(hass, "sensor.golf_fuel_consumed_this_month")
    assert float(s.state) == 1.0 and s.attributes["state_held"] is False


async def test_a_fuel_figure_from_the_trip_computer_needs_no_stock_correction(hass, vehicle_entry, period_lines):
    """ADR-0049, point 2: with the trip computer the fuel stock is not
    missing, it is not needed — the sensor follows the line."""
    month = line("month", MONTH_START, "2026-10-31T23:00:00.000Z", fuel_consumed_l=2.55)
    month.update(fuel_level_corrected=True, fuel_consumed_source="trip_computer")
    period_lines.append(month)
    await _setup(hass, vehicle_entry)
    period_lines[0] = dict(month, fuel_consumed_l=2.7, fuel_level_corrected=False)
    await _rewrite(hass, vehicle_entry, "a7c1")
    s = _state(hass, "sensor.volvo_fuel_consumed_this_month")
    assert float(s.state) == 2.7 and s.attributes["state_held"] is False


async def test_a_correction_that_was_never_there_is_not_missing(hass, vehicle_entry, period_lines):
    """ADR-0047, point 4: a petrol car has no state of charge to correct
    the cost per 100 km with; its line is shown as it is."""
    month = line("month", MONTH_START, "2026-10-31T23:00:00.000Z", eur_per_100km=9.5)
    month.update(fuel_level_corrected=True, soc_corrected=False)
    period_lines.append(month)
    await _setup(hass, vehicle_entry)
    s = _state(hass, "sensor.volvo_cost_per_100_km_this_month")
    assert float(s.state) == 9.5 and s.attributes["state_held"] is False
    period_lines[0] = dict(month, eur_per_100km=9.6)
    await _rewrite(hass, vehicle_entry, "a7c1")
    s = _state(hass, "sensor.volvo_cost_per_100_km_this_month")
    assert float(s.state) == 9.6 and s.attributes["state_held"] is False
    period_lines[0] = dict(month, eur_per_100km=25.0, fuel_level_corrected=False)
    await _rewrite(hass, vehicle_entry, "a7c1")
    s = _state(hass, "sensor.volvo_cost_per_100_km_this_month")
    assert float(s.state) == 9.6 and s.attributes["state_held"] is True


async def test_the_held_value_survives_a_restart(hass, vehicle_entry, period_lines):
    """ADR-0047, point 3: the minute after a restart shows the value from
    before it — the remembered value comes back with the restore state."""
    month = line("month", MONTH_START, "2026-10-31T23:00:00.000Z", fuel_consumed_l=10.6)
    period_lines.append(month)
    await _setup(hass, vehicle_entry)
    assert float(_state(hass, "sensor.volvo_fuel_consumed_this_month").state) == 10.6
    # The restart: the entities go away with their restore state and come
    # back to a line whose snapshot was unavailable — no correction yet.
    period_lines[0] = dict(month, fuel_consumed_l=16.8, fuel_level_corrected=False)
    assert await hass.config_entries.async_reload(vehicle_entry.entry_id)
    await _settle(hass, vehicle_entry)
    s = _state(hass, "sensor.volvo_fuel_consumed_this_month")
    assert float(s.state) == 10.6 and s.attributes["state_held"] is True
    period_lines[0] = dict(month, fuel_consumed_l=10.6)
    await _rewrite(hass, vehicle_entry, "a7c1")
    s = _state(hass, "sensor.volvo_fuel_consumed_this_month")
    assert float(s.state) == 10.6 and s.attributes["state_held"] is False


async def test_a_trip_reaches_the_month_through_l1(hass, vehicle_entry, tmp_path, freezer):
    freezer.move_to(T0)
    hass.states.async_set("sensor.volvo_odometer", "1000", KM)
    hass.states.async_set("device_tracker.volvo", "home",
                          {"latitude": 51.0, "longitude": 7.0, "gps_accuracy": 10})
    await _setup(hass, vehicle_entry)
    end = await _drive(hass, vehicle_entry, freezer, 60, 1000)
    await _standstill(hass, vehicle_entry, freezer, end + 40)

    month = l1.current_periods(tmp_path, V)["month"]
    s = _state(hass, "sensor.volvo_distance_this_month")
    assert float(s.state) == month["distance_km"] == 14
    assert s.attributes["start"] == month["start"]


async def test_unavailable_while_l1_is_rebuilt(hass, vehicle_entry):
    await _setup(hass, vehicle_entry)
    capture = vehicle_entry.runtime_data.capture
    capture.set_recomputing(True)
    await hass.async_block_till_done()
    assert _state(hass, "sensor.volvo_distance_this_month").state == "unavailable"
    assert _state(hass, "sensor.volvo_fuel_per_100_km_in_total").state == "unavailable"
    capture.set_recomputing(False)
    await hass.async_block_till_done()
    assert _state(hass, "sensor.volvo_distance_this_month").state == "0"


def test_every_metric_has_a_name_and_an_icon():
    from custom_components.vledger.sensor import (
        LIFETIME_SENSORS,
        METRICS,
        PERIODS,
        Metric,
        corrected,
    )

    assert {m.key for m in METRICS} == set(periods.METRICS)
    keys = {f"{m.key}_{p}": m for m in METRICS for p in PERIODS}
    keys.update({d.key: d for d in LIFETIME_SENSORS})
    icons = json.loads((ROOT / "icons.json").read_text())["entity"]["sensor"]
    assert set(keys) <= set(icons)
    for lang in ("strings.json", "translations/en.json", "translations/de.json"):
        sensors = json.loads((ROOT / lang).read_text())["entity"]["sensor"]
        for key, m in keys.items():
            assert sensors[key]["name"], (lang, key)
            named = set(sensors[key]["state_attributes"])
            # A sensor that can hold its value names the attribute that says so (ADR-0047).
            assert ("state_held" in named) == bool(m.rests_on), (lang, key)
            if isinstance(m, Metric):
                held = {"state_held"} if m.rests_on else set()
                assert {"start", "end", "open", "gaps", "state_quality", *corrected(m.needs), *held} == named
