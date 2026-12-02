# SPDX-License-Identifier: BSD-3-Clause
"""The flows, step by step, refusals included."""

import json
from pathlib import Path

from custom_components.vledger import config_flow
from custom_components.vledger.const import (
    DATA_KIND,
    DATA_SUBJECT,
    DOMAIN,
    OPT_BASE_PATH,
)
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

from vledger import config as vconfig
from vledger import l0

ROOT = Path(__file__).resolve().parents[2] / "custom_components/vledger"


async def _start(hass, kind):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": kind})


async def test_a_vehicle_in_four_steps(hass):
    hass.states.async_set("sensor.volvo_fuel", "50", {"unit_of_measurement": "%"})
    hass.states.async_set("sensor.volvo_charging", "Idle", {"options": ["Idle", "Charging", "Done"]})
    result = await _start(hass, "vehicle")
    assert result["step_id"] == "vehicle"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"name": "Volvo"})
    assert result["step_id"] == "roles"

    # No movement role: refused, same step again.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"fuel_level": "sensor.volvo_fuel"})
    assert result["step_id"] == "roles" and result["errors"] == {"base": "no_movement_role"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        "odometer": "sensor.volvo_odometer", "fuel_level": "sensor.volvo_fuel",
        "charging_state": "sensor.volvo_charging"})
    assert result["step_id"] == "mapping"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"charging_state": ["Charging"]})
    assert result["step_id"] == "parameters"

    # Fuel level in %: the tank capacity is demanded.
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"fuel": "petrol"})
    assert result["step_id"] == "parameters"
    assert result["errors"] == {"tank_capacity_l": "tank_capacity_required"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"fuel": "petrol", "tank_capacity_l": 71})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.data[DATA_KIND] == "vehicle" and len(entry.data[DATA_SUBJECT]) == 32
    assert entry.unique_id == entry.data[DATA_SUBJECT]
    opts = entry.options
    assert opts["name"] == "Volvo"
    assert opts["roles"]["charging_state"] == {"entity": "sensor.volvo_charging", "map": {"charging": ["Charging"]}}
    assert opts["parameters"]["tank_capacity_l"] == 71 and opts["parameters"]["eta_ice"] == 0.28
    assert opts["thresholds"]["t_still_s"] == 1800
    assert opts[OPT_BASE_PATH].endswith("/vledger")


async def test_a_vehicle_without_enumerated_roles_skips_the_mapping(hass):
    result = await _start(hass, "vehicle")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"name": "Bike"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"position": "device_tracker.bike"})
    assert result["step_id"] == "parameters"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].options["parameters"]["fuel"] is None


async def test_a_chargepoint_in_one_step(hass):
    result = await _start(hass, "chargepoint")
    assert result["step_id"] == "chargepoint"
    # The tariff is an amount in the instance's currency (ADR-0029).
    tariff = next(v for k, v in result["data_schema"].schema.items() if k.schema == "eur_per_kwh")
    assert tariff.config["unit_of_measurement"] == f"{hass.config.currency}/kWh"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        "name": "Home", "location": {"latitude": 48.1, "longitude": 11.5, "radius": 40},
        "meter": "sensor.wallbox_energy", "eur_per_kwh": 0.30, "from": "2026-01-01"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    opts = result["result"].options
    assert opts["radius_m"] == 40 and opts["meter"] == {"entity": "sensor.wallbox_energy"}
    assert opts["power_kw"] is None
    assert opts["tariffs"] == [{"from": "2026-01-01", "eur_per_kwh": 0.30}]
    assert result["result"].data[DATA_KIND] == "chargepoint"


async def test_options_add_a_tariff_appends(hass):
    result = await _start(hass, "chargepoint")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        "name": "Home", "location": {"latitude": 48.1, "longitude": 11.5, "radius": 40},
        "eur_per_kwh": 0.30, "from": "2026-01-01"})
    entry = result["result"]          # created and set up by the flow
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "add_tariff"})
    assert result["step_id"] == "add_tariff"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"eur_per_kwh": 0.34, "from": "2026-07-01"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["tariffs"] == [{"from": "2026-01-01", "eur_per_kwh": 0.30},
                                        {"from": "2026-07-01", "eur_per_kwh": 0.34}]
    await hass.config_entries.async_unload(entry.entry_id)


async def test_options_set_the_charging_power_and_a_tariff_keeps_it(hass):
    """ADR-0038: the power is optional, set in its own step, and survives
    the next tariff."""
    result = await _start(hass, "chargepoint")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        "name": "Home", "location": {"latitude": 48.1, "longitude": 11.5, "radius": 40},
        "eur_per_kwh": 0.30, "from": "2026-01-01"})
    entry = result["result"]
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "power"})
    assert result["step_id"] == "power"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"power_kw": 6.35})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["power_kw"] == 6.35

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "add_tariff"})
    await hass.config_entries.options.async_configure(result["flow_id"], {"eur_per_kwh": 0.34, "from": "2026-07-01"})
    await hass.async_block_till_done()
    assert entry.options["power_kw"] == 6.35

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "power"})
    await hass.config_entries.options.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert entry.options["power_kw"] is None
    await hass.config_entries.async_unload(entry.entry_id)


async def test_options_thresholds_are_prefilled_and_kept_complete(hass, vehicle_entry):
    hass.states.async_set("sensor.volvo_odometer", "100")
    vehicle_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(vehicle_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(vehicle_entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "thresholds"})
    assert result["step_id"] == "thresholds"
    suggested = {k.schema: k.description["suggested_value"] for k in result["data_schema"].schema}
    assert suggested["heartbeat_s"] == 600 and suggested["t_still_s"] == 1800
    submitted = dict(suggested, t_still_s=2400)
    result = await hass.config_entries.options.async_configure(result["flow_id"], submitted)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert vehicle_entry.options["thresholds"]["t_still_s"] == 2400
    assert vehicle_entry.options["thresholds"]["heartbeat_s"] == 600
    await hass.config_entries.async_unload(vehicle_entry.entry_id)



async def _options_step(hass, entry, step):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    return result, await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": step})


async def test_options_menu_offers_measurement_times_after_the_mapping(hass, vehicle_entry):
    """ADR-0072 point 1: roles, mapping, measurement times, parameters, thresholds."""
    hass.states.async_set("sensor.volvo_odometer", "100")
    vehicle_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(vehicle_entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_init(vehicle_entry.entry_id)
    assert result["menu_options"][:5] == ["roles", "mapping", "measurement_times", "parameters", "thresholds"]
    await hass.config_entries.async_unload(vehicle_entry.entry_id)


async def test_options_measurement_times_name_each_roles_attribute(hass, vehicle_entry):
    """ADR-0072 point 1: one optional attribute selector per assigned role,
    bound to its entity and pre-filled; empty means none."""
    hass.states.async_set("sensor.volvo_odometer", "100", {"measured": "2026-11-20T10:00:00+00:00"})
    roles = dict(vehicle_entry.options["roles"])
    roles["position"] = dict(roles["position"], measured_at="last_fix")
    vehicle_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(vehicle_entry, options=dict(vehicle_entry.options, roles=roles))
    assert await hass.config_entries.async_setup(vehicle_entry.entry_id)
    await hass.async_block_till_done()

    _, result = await _options_step(hass, vehicle_entry, "measurement_times")
    assert result["step_id"] == "measurement_times"
    fields = {k.schema: (k, v) for k, v in result["data_schema"].schema.items()}
    assert set(fields) == {"odometer", "position", "charging_state"}
    assert all(type(k).__name__ == "Optional" for k, _ in fields.values())
    assert {r: v.config["entity_id"] for r, (_, v) in fields.items()} == {
        "odometer": "sensor.volvo_odometer", "position": "device_tracker.volvo",
        "charging_state": "sensor.volvo_charging"}
    suggested = {r: (k.description or {}).get("suggested_value") for r, (k, _) in fields.items()}
    assert suggested == {"odometer": None, "position": "last_fix", "charging_state": None}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"odometer": "measured", "position": ""})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    got = vehicle_entry.options["roles"]
    assert got["odometer"] == {"entity": "sensor.volvo_odometer", "measured_at": "measured"}
    assert got["position"] == {"entity": "device_tracker.volvo"}
    assert got["charging_state"] == {"entity": "sensor.volvo_charging", "map": {"charging": ["Charging"]}}
    await hass.config_entries.async_unload(vehicle_entry.entry_id)


async def test_options_roles_drop_measured_at_when_the_entity_changes(hass, vehicle_entry):
    """ADR-0072 point 3: an attribute names something only on its entity."""
    hass.states.async_set("sensor.volvo_odometer", "100")
    roles = {r: dict(s, measured_at="measured") for r, s in vehicle_entry.options["roles"].items()}
    vehicle_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(vehicle_entry, options=dict(vehicle_entry.options, roles=roles))
    assert await hass.config_entries.async_setup(vehicle_entry.entry_id)
    await hass.async_block_till_done()

    _, result = await _options_step(hass, vehicle_entry, "roles")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {
        "odometer": "sensor.volvo_odometer", "position": "device_tracker.other",
        "charging_state": "sensor.volvo_charging"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    got = vehicle_entry.options["roles"]
    assert got["odometer"]["measured_at"] == "measured"
    assert got["position"] == {"entity": "device_tracker.other"}
    assert got["charging_state"]["measured_at"] == "measured"
    assert got["charging_state"]["map"] == {"charging": ["Charging"]}
    await hass.config_entries.async_unload(vehicle_entry.entry_id)


async def test_the_setup_flow_asks_for_no_measured_at(hass):
    """ADR-0072 point 2."""
    result = await _start(hass, "vehicle")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"name": "Volvo"})
    assert result["step_id"] == "roles"
    assert not any("measured" in str(k.schema) for k in result["data_schema"].schema)

def test_the_forms_offer_every_role_parameter_and_threshold_the_library_has():
    """ISSUE-0041: the flows restate the library's key lists by hand, and
    so do the translations; a key the library adds or renames shows up
    here, not as a field quietly missing from the form."""
    keys = {k.schema for k in config_flow._all_parameters_schema().schema}
    assert keys == set(vconfig.DEFAULT_PARAMETERS)
    assert set(config_flow._THRESHOLD_UNITS) == set(vconfig.DEFAULT_THRESHOLDS)
    assert set(config_flow._ROLE_DOMAINS) == set(l0.VEHICLE_ROLES)
    for lang in ("strings.json", "translations/en.json", "translations/de.json"):
        steps = json.loads((ROOT / lang).read_text())["options"]["step"]
        assert set(steps["parameters"]["data"]) == set(vconfig.DEFAULT_PARAMETERS), lang
        assert set(steps["thresholds"]["data"]) == set(vconfig.DEFAULT_THRESHOLDS), lang
        assert set(steps["roles"]["data"]) == set(l0.VEHICLE_ROLES), lang
        assert set(steps["mapping"]["data"]) == set(vconfig.DOMAIN_STATES), lang
        assert set(steps["measurement_times"]["data"]) == set(l0.VEHICLE_ROLES), lang
