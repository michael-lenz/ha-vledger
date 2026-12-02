# SPDX-License-Identifier: BSD-3-Clause
"""REQ-0101: position data appears neither in Home Assistant logs nor in
diagnostics in clear text.

Derived from the requirement, README.md's *Privacy* ("The position history is
personal data. It stays on your instance [...] and is redacted from logs and
diagnostics"; "Knows your charge points. Home, work, anywhere fixed:
position, ...") and the user guide's *In Home Assistant*: a vehicle's roles,
the position among them; a charge point's "location and radius on the map";
the raw log written from the moment an entry is set up; reloading an entry
from its menu; and **Download diagnostics** (the entry's menu), with "the last
value of every role" and "Positions are redacted".

What counts as a position is what the user documentation calls one: the
latitude and longitude a position role's tracker reports, and a charge
point's location. The tests give each a value no other number of the instance
shares and look for its digits in what the user downloads or reads in the log.

The logs are Home Assistant's log as a user reads it with debug logging on:
every record any logger writes while the ledger is set up and works, at every
level down to debug.

Home Assistant starts with nothing of the ledger configured. The tests do what
the frontend does — call the config flow, config entry and diagnostics
endpoints over HTTP, choosing every field by the label the frontend shows —
and set the tracker's states as a vehicle integration would. Nothing of
``vledger`` or of the integration is imported."""

import asyncio
import json
import logging

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from browser import ENTRIES, Browser, open_frontend
from homeassistant.core import HomeAssistant

pytestmark = [pytest.mark.req("REQ-0101")]

ODOMETER, TRACKER = "sensor.car_odometer", "device_tracker.car"

# Where the vehicle is seen, in turn: coordinates with six decimals that no
# other number of the instance shares (Home Assistant's own home lies at
# 52.52, 13.40, browser.py).
FIXES = [(48.137154, 11.575382), (48.139127, 11.580186), (48.143913, 11.558211)]
# A charge point's location, likewise.
WALLBOX = {"latitude": 47.998617, "longitude": 7.852354, "radius": 40}


def digits(value):
    """What of a coordinate gives the place away: its degrees and first three
    decimals, as any rendering of it to three decimals or more begins."""
    whole, decimals = f"{value:.6f}".split(".")
    return f"{whole}.{decimals[:3]}"


POSITIONS = [digits(c) for fix in FIXES for c in fix]
LOCATION = [digits(WALLBOX["latitude"]), digits(WALLBOX["longitude"])]


# --- what the browser does ---------------------------------------------------

@pytest.fixture
async def ui(hass: HomeAssistant, tmp_path, enable_custom_integrations, hass_client):
    """A Home Assistant with its frontend's API and diagnostics, and nothing
    configured for the ledger. The configuration directory is a temporary one,
    so the raw log lands under it."""
    return UI(hass, await open_frontend(hass, tmp_path, hass_client, "diagnostics"))


class UI(Browser):
    async def diagnostics(self, entry_id):
        """The entry's menu → Download diagnostics."""
        return await self.get(f"/api/diagnostics/config_entry/{entry_id}")

    async def reload(self, entry_id):
        """The entry's menu → Reload."""
        await self.post(f"{ENTRIES}/{entry_id}/reload")
        await settle(self.hass)

    async def entry(self, title):
        [entry] = [e for e in await self.entries() if e["title"] == title]
        assert entry["state"] == "loaded", entry
        return entry["entry_id"]


async def settle(hass):
    """Let the entry come up and capture write what it was handed: its writes
    run off the event loop."""
    for _ in range(10):
        await hass.async_block_till_done()
        await asyncio.sleep(0.05)


def odometer(hass, km):
    hass.states.async_set(ODOMETER, str(km), {"unit_of_measurement": "km",
                                              "device_class": "distance",
                                              "state_class": "total_increasing"})


def seen_at(hass, fix):
    """The vehicle's tracker, as a vehicle integration reports a GPS fix."""
    latitude, longitude = fix
    hass.states.async_set(TRACKER, "not_home", {
        "source_type": "gps", "latitude": latitude, "longitude": longitude,
        "gps_accuracy": 12, "friendly_name": "Car"})


async def add_vehicle(ui, name="Family car"):
    """Add integration → Vehicle Ledger → A vehicle: Name; Roles, the odometer
    and the position; Parameters as shown."""
    odometer(ui.hass, 12345)
    seen_at(ui.hass, FIXES[0])
    flow = await ui.config_flow()
    await flow.choose("A vehicle")
    await flow.fill({"Name": name})
    await flow.fill({"Odometer": ODOMETER, "Position": TRACKER})
    while flow.step["type"] == "form":     # Mapping, if shown; Parameters
        await flow.fill({})
    assert flow.step["type"] == "create_entry", flow.step
    await settle(ui.hass)
    return await ui.entry(name)


async def drive(ui):
    """The vehicle moves on through every fix, the odometer counting, then its
    tracker drops out and comes back where it was last seen."""
    for km, fix in enumerate(FIXES[1:], start=12346):
        odometer(ui.hass, km)
        seen_at(ui.hass, fix)
        await settle(ui.hass)
    ui.hass.states.async_set(TRACKER, "unavailable", {})
    await settle(ui.hass)
    seen_at(ui.hass, FIXES[-1])
    await settle(ui.hass)


async def add_chargepoint(ui, name="Wallbox"):
    """Add integration → Vehicle Ledger → A charge point: name, location and
    radius on the map, and the first tariff."""
    flow = await ui.config_flow()
    await flow.choose("A charge point")
    await flow.fill({"Name": name, "Location and radius": WALLBOX,
                     "Tariff": 0.31, "Tariff valid from": "2026-01-01"})
    assert flow.step["type"] == "create_entry", flow.step
    await settle(ui.hass)
    return await ui.entry(name)


def in_clear(text, coordinates):
    """The coordinates whose digits ``text`` shows."""
    return [c for c in coordinates if c in text]


# --- the tests ---------------------------------------------------------------

async def test_a_vehicle_s_diagnostics_show_none_of_its_positions(ui):
    """A vehicle with a position role, seen at three places: its downloaded
    diagnostics carry its roles' last values and none of the coordinates its
    tracker reported."""
    entry_id = await add_vehicle(ui)
    await drive(ui)
    diagnostics = await ui.diagnostics(entry_id)
    text = json.dumps(diagnostics)
    assert "position" in text, text[:2000]
    assert in_clear(text, POSITIONS) == [], text


async def test_a_charge_point_s_diagnostics_do_not_show_its_location(ui):
    """A charge point set up at a place on the map: its downloaded diagnostics
    do not show where it is, nor do the diagnostics of a vehicle set up beside
    it."""
    chargepoint = await add_chargepoint(ui)
    vehicle = await add_vehicle(ui)
    await drive(ui)
    for entry_id in (chargepoint, vehicle):
        text = json.dumps(await ui.diagnostics(entry_id))
        assert in_clear(text, LOCATION + POSITIONS) == [], (entry_id, text)


async def test_the_integration_logs_no_position(ui, caplog):
    """With every logger at debug, a charge point and a vehicle set up, the
    vehicle seen at three places, its tracker dropping out and back, both
    entries reloaded and their diagnostics downloaded: no record of Home
    Assistant's log shows a coordinate of the vehicle or the charge point's
    location."""
    caplog.set_level(logging.DEBUG)
    chargepoint = await add_chargepoint(ui)
    vehicle = await add_vehicle(ui)
    await drive(ui)
    for entry_id in (chargepoint, vehicle):
        await ui.reload(entry_id)
        await ui.diagnostics(entry_id)
    seen_at(ui.hass, FIXES[0])
    await settle(ui.hass)

    assert caplog.records
    shown = [(r.name, r.levelname, text) for r in caplog.records
             for text in [caplog.handler.format(r)]
             if in_clear(text, POSITIONS + LOCATION)]
    assert shown == [], shown
