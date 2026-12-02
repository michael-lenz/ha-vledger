# SPDX-License-Identifier: BSD-3-Clause
"""Which energies a vehicle has (ADR-0080): electricity with a net battery
capacity or a soc or charging_state role, the battery side only with the
capacity as well."""

from custom_components.vledger.l1view import kinds_of
from custom_components.vledger.metrics import (
    BATTERY,
    BOTH,
    ELECTRICITY,
    FUEL,
    METRICS,
    energies,
    wanted,
)
from custom_components.vledger.receipt_desk import (
    CHARGING,
    REFUELLING,
    forms_of,
    has_capacity,
)

ODOMETER = {"odometer": {"entity": "sensor.odometer"}}


def config(roles=(), **parameters):
    return {"roles": {**ODOMETER, **{r: {"entity": f"sensor.{r}"} for r in roles}},
            "parameters": parameters}


def test_the_charging_form_follows_the_capacity_or_a_charging_role():
    assert forms_of(config(fuel="petrol")) == (REFUELLING,)
    assert forms_of(config(("plug_state",), fuel="petrol")) == (REFUELLING,)   # no session from it
    assert forms_of(config(("soc",))) == (CHARGING,)
    assert forms_of(config(("charging_state",), fuel="diesel")) == (REFUELLING, CHARGING)
    assert forms_of(config(battery_net_kwh=58)) == (CHARGING,)
    assert forms_of(config(battery_net_kwh=None)) == ()


def test_the_battery_side_waits_for_the_capacity():
    soc_only = config(("soc",))
    has = energies(kinds_of(soc_only), has_capacity(soc_only))
    assert ELECTRICITY in has and BATTERY not in has
    shown = {m.key for m in METRICS if wanted(m.needs, m.battery, has)}
    assert {"grid_kwh", "electricity_cost_eur", "grid_kwh_per_100km", "charge_cycles"} <= shown
    assert not {"battery_kwh", "battery_kwh_per_100km"} & shown

    with_capacity = config(("soc",), fuel="petrol", battery_net_kwh=10.4)
    has = energies(kinds_of(with_capacity), has_capacity(with_capacity))
    assert {FUEL, ELECTRICITY, BOTH, BATTERY} <= has
    assert all(wanted(m.needs, m.battery, has) for m in METRICS)

    # The capacity without electricity cannot happen, and gives nothing alone.
    assert BATTERY not in energies((), capacity=True)
    petrol = config(fuel="petrol")
    has = energies(kinds_of(petrol), has_capacity(petrol))
    assert not {m.key for m in METRICS if wanted(m.needs, m.battery, has)} & {
        "grid_kwh", "charge_cycles", "electric_energy_share", "electricity_eur_per_100km"}
