# SPDX-License-Identifier: BSD-3-Clause
"""The integration's tests run against a real Home Assistant core, through
pytest-homeassistant-custom-component (the ``ha`` extra); tests/conftest.py
leaves this directory out when it is not installed."""

import pytest
from custom_components.vledger.const import (
    DATA_KIND,
    DATA_SUBJECT,
    DOMAIN,
    OPT_BASE_PATH,
)
from homeassistant.components import frontend
from pytest_homeassistant_custom_component.common import MockConfigEntry

import vledger.derivations  # noqa: F401 — the real derivations register first, so a stand-in replaces one
from vledger import config as vconfig
from vledger import l1


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    """Let Home Assistant load custom_components/vledger."""


@pytest.fixture(autouse=True)
def _frontend(request):
    """Home Assistant's frontend, stood in for wherever there is a ``hass``:
    the integration depends on it to load the card (ADR-0039, point 2), and
    the real one needs the home-assistant-frontend package, which the test
    plugin does not bring. What the integration asks of it is the set of
    extra module URLs, and that is the real one. ``http`` is set up for
    real, as a dependency."""
    if "hass" not in request.fixturenames:
        return
    hass = request.getfixturevalue("hass")
    hass.data[frontend.DATA_EXTRA_MODULE_URL] = frontend.UrlManager(lambda *_: None, [])
    hass.config.components.add("frontend")


@pytest.fixture
def vehicle_entry(tmp_path):
    """A petrol car with a ``charging_state`` role and no net battery
    capacity: fuel, and electricity without the battery side (ADR-0080)."""
    options = vconfig.vehicle(
        "Volvo",
        {"odometer": {"entity": "sensor.volvo_odometer"},
         "position": {"entity": "device_tracker.volvo"},
         "charging_state": {"entity": "sensor.volvo_charging", "map": {"charging": ["Charging"]}}},
        {"fuel": "petrol", "tank_capacity_l": 71},
        {"heartbeat_s": 600},
    )
    options[OPT_BASE_PATH] = str(tmp_path)
    return MockConfigEntry(
        domain=DOMAIN, title="Volvo", unique_id="a7c1",
        data={DATA_KIND: "vehicle", DATA_SUBJECT: "a7c1"}, options=options,
    )


@pytest.fixture
def phev_entry(tmp_path):
    options = vconfig.vehicle(
        "Golf", {"odometer": {"entity": "sensor.golf_odometer"}},
        {"fuel": "petrol", "tank_capacity_l": 40, "battery_net_kwh": 10.4})
    options[OPT_BASE_PATH] = str(tmp_path)
    return MockConfigEntry(domain=DOMAIN, title="Golf", unique_id="b8d2",
                           data={DATA_KIND: "vehicle", DATA_SUBJECT: "b8d2"}, options=options)


@pytest.fixture
def petrol_entry(tmp_path):
    """A vehicle with a fuel, no net battery capacity and neither a ``soc``
    nor a ``charging_state`` role: no electricity (ADR-0080, point 1)."""
    options = vconfig.vehicle(
        "Polo", {"odometer": {"entity": "sensor.polo_odometer"},
                 "plug_state": {"entity": "binary_sensor.polo_plug"}},
        {"fuel": "petrol", "tank_capacity_l": 45})
    options[OPT_BASE_PATH] = str(tmp_path)
    return MockConfigEntry(domain=DOMAIN, title="Polo", unique_id="d4f5",
                           data={DATA_KIND: "vehicle", DATA_SUBJECT: "d4f5"}, options=options)


@pytest.fixture
def stand_in(monkeypatch):
    """Stand-in derivations: per kind, the events they are given."""
    events: dict[str, list[dict]] = {"trip": [], "refuelling": [], "charging": []}
    for kind, given in events.items():
        monkeypatch.setitem(l1.DERIVATIONS, kind, lambda base, subject, since, given=given: list(given))
    return events


@pytest.fixture
def chargepoint_entry(tmp_path):
    options = vconfig.chargepoint("Home", 48.1, 11.5, 50, [{"from": "2026-01-01", "eur_per_kwh": 0.3}])
    options[OPT_BASE_PATH] = str(tmp_path)
    return MockConfigEntry(domain=DOMAIN, title="Home", unique_id="c9e3",
                           data={DATA_KIND: "chargepoint", DATA_SUBJECT: "c9e3"}, options=options)


@pytest.fixture
def period_lines(monkeypatch):
    """A stand-in for the periods: the lines it is given, whatever L1 holds."""
    lines: list[dict] = []
    monkeypatch.setattr(l1, "PERIODS", lambda base, subject, events: list(lines))
    return lines
