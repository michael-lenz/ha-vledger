# Glossary

*Design document — the one English spelling of every domain term, fixed
here so code, documentation and the requirements register cannot drift
apart (ADR-0069). A term used anywhere in this repository means what this
page says; a new term is added here before it is used.*

## Data and layers

**L0, the raw log.** Unprocessed state changes, markers and configuration
states, as JSON Lines, one stream per vehicle and per charge point, rotated
by UTC month. Written once, never modified, never deleted.

**L1, the derivation.** Events and metrics computed from L0, receipts and
configuration — and from nothing else. Files next to L0; deletable and
regenerable at any time. The batch derivation's L1 is authoritative; what
Home Assistant shows is a rendering of it.

**Marker.** An L0 record that is not a state: the *start marker* with a
snapshot of every assigned role, the *stop marker* at orderly shutdown, and
the periodic *heartbeat*. A **capture gap** is a span the markers show
nothing was captured in; nothing is interpolated across one. A capture
gap is **bridged** for the trips when the vehicle's distance source —
the first of `odometer`, `trip_distance`, `position` its stream holds —
reads at the gap's end what it read before the gap's start, and no
movement of any role lies inside it: the vehicle drove nothing in it,
and the gap neither ends a trip nor marks one `incomplete` (ADR-0037).
Every other reading of the gap stays: the events' and periods' `gaps`
count it. A `silence` or `open` gap, and a gap of a vehicle that reports
per driving cycle, is never bridged.

**Configuration state.** The complete configuration of a vehicle or charge
point, written to L0 whenever any of it changes, so a derivation can read
the configuration that was in force at any moment.

**Schema version.** The version of the L0 record layout, carried by every
record; every earlier version stays readable.

**Subject.** What a stream belongs to: a vehicle or a charge point, named
by the UUID the integration mints when it is created — the subject id,
which names its directory on disk and is what `--vehicle ID` and
`--chargepoint ID` take ([l0-format.md](l0-format.md#subjects)).

**Data directory.** The directory that holds one directory per subject,
`vehicle-<id>` or `chargepoint-<id>`, each with its L0 stream and its L1,
and a vehicle's receipts beside them. Every `vledger` verb works on one,
given as `--base DIR` or by `VLEDGER_BASE`, the current directory
otherwise; under Home Assistant it is `<config>/vledger/` unless the
entry's **Storage** step sets another
([user-guide.md](user-guide.md#where-the-data-is)).

## Sources

**Source entity.** An entity of any other integration that reports vehicle
or charge point data. The system reads it and never asks it to refresh.

**Role.** The domain meaning of a source entity: `odometer`, `position` —
a device tracker, or the sensor pair `position_latitude` and
`position_longitude` — `trip_distance`, `trip_consumption`, `fuel_level`,
`soc`, `charging_state`,
`plug_state`, `ignition`, `engine`, `lock`, `in_use`, `fuel_flap`,
`outside_temperature`, `fuel_price` for a vehicle;
`energy_meter` for a charge point — and `power`, which nothing assigns
yet (ISSUE-0023). Every role is optional; what a vehicle can do follows
from the roles it has.

**Movement role.** `odometer`, `position` (in either form) or
`trip_distance` — a role whose
change means the vehicle moved. At least one is mandatory.

**Trip computer.** The car's own trip meter: its distance since its reset
is the trip counter (`trip_distance`), its average consumption since the
same reset is `trip_consumption`, in L/100 km. Together they say how much
fuel the car measured since the reset — distance × average / 100 — and the
difference between two readings is a trip's fuel, to a tenth of a litre
where the fuel level sensor errs by one (ADR-0025).

**Sampling interval.** The actual time between two updates of a source
entity, as measured, not as promised: a state line's time minus the last
report of the value it replaces. It bounds what can be detected: T_still
must be at least twice the longest sampling interval of the movement
roles. It is Home Assistant's update cadence; a source that updates more
slowly than it is polled shows its own only through `measured_at`.

**Change interval.** The time between two changes of a role's value — two
of its L0 lines. A change happens at an update, but not at every one, so
the change interval is an upper bound on the sampling interval and never
stands in for it.

**State mapping.** For an enumerated role such as `charging_state`, the
configured correspondence between the source's values and the domain
states (`charging`, not charging).

## Events

**Event.** A trip, a charging session or a refuelling — the things the
derivation finds in L0.

**Energy.** What a vehicle runs on: fuel, electricity or both, which
follows from its configuration — a fuel set; a net battery capacity, or a
state of charge or charging state role. Each energy has its event kind
(refuelling, charging session), its receipt and its metrics; a vehicle
gets the forms, entities and card sections of the energies it uses, and
the battery-side figures only with a net battery capacity.

**Trip.** The span between two standstills, with start and destination,
zones, distance, waypoints and mean outside temperature.

**Standstill.** A span of at least **T_still** in which no movement role
changes and the vehicle is not reported in use by a span that began
within T_still of its last movement — a use that began later is the next
trip's (ADR-0048).

**Leg.** On a vehicle that reports once per driving cycle (ADR-0024): one
drive from its **departure** — an unlock, an engine start, the trip
counter's reset — to its **arrival**, the upload of odometer, trip counter
and position at the stop. An unlock just before or after an arrival is the
driver getting out, and one that T_still later has produced no sign of
driving — another marker, an in-use report, a movement — was a door
(ADR-0050). Legs whose stops are shorter than T_still are one trip; a
stop is measured from the arrival to the next departure. A departure the
engine, the ignition or an in-use report has confirmed is a drive under
way before its arrival exists, and the periods read the stock no later
than it (ADR-0048).

**Dropout.** A state that is not a value — `unavailable`, `unknown`. A
measuring role holds its last number through one, and so does every
value read from it (ADR-0046); only a capture gap unreads a value. The
settled level of a refuelling waits for the first number after a
dropout, and the outside-temperature filter restarts after one.

**In use.** The vehicle's own report that it is being used — on the
reference vehicle the integration's car connection, `car_in_use`. A span in
use is movement from its first report to its last, however far apart they
are (ADR-0021); it is no movement role, so it neither satisfies the
mandatory one nor gives a distance. The T_still rule counts its interval:
at 30 minutes, T_still has to be 60.

**Not-driving marker.** A change of ignition, plug state, charging state, lock or engine
that says when the vehicle was not driving: *ignition off*, *plugged in*
and *charging* begin not driving and can end a trip; *ignition on* and
*unplugged* end it and can start one, and so do *unlocked* and *engine
running* — which never end a trip, since a car locks itself on driving off
and an engine stops while a hybrid drives on (ADR-0021). The end of
charging is none — it comes when the battery is full, not when the driver
leaves. A marker only moves the boundary of a trip the movement roles
found, by at most T_still, never creates one (FAH-02, ADR-0012).

**Waypoint.** A position recorded during a trip, plus the one the vehicle
stood at before it moved. A fix's `gps_accuracy` of 0 means unknown, not
exact — the reference vehicle reports 0 for every fix (ISSUE-0004).

**Charging session.** From the charging state turning to `charging` until
it turns away, with SoC at start and end, position, charge point and the
energies below. A vehicle without a charging state has a session where
its SoC rises at standstill by more than the **charging threshold**.

**Refuelling.** A rise of the fuel quantity, at unchanged odometer, by at
least the refuelling threshold within one sampling interval; where no
odometer is assigned, while no other movement role moved. Rises that
follow one another within **T_settle** at unchanged odometer are one
refuelling. Its level after is read only once T_settle has elapsed after
the last rise — the value in effect then, or the first after the sensor
came back if it had dropped out. A rise across movement counts too when
the vehicle stopped and started again in between, or its fuel flap opened
(ADR-0022): a vehicle reporting its level once per driving cycle shows a
refuelling only at its next stop. A fuel level in % is litres of the tank
capacity; without one, no refuelling is detected.

**Candidate.** An event the derivation detected that still waits for a
receipt: every refuelling, and every charging session whose charge point is
foreign. A candidate without a receipt stays visible as *unconfirmed* and is
never silently dropped. A charging session at a configured charge point is
not a candidate — the charge point confirms it.

## Receipts

**Receipt.** A manually entered record of a refuelling (litres, price, full
tank or not) or of a charge (billed kWh, price). Receipts are stored apart
from L0, append-only, each under a UUID of its own; a correction or
cancellation is a new receipt pointing at the old one.

**Anchor time.** The time a receipt names as the moment of its event. A
receipt refers to its event by anchor time only, never by a derived id,
because derived ids do not survive a recomputation.

**Matching.** Pairing receipts with detected events, redone on every
derivation: a receipt goes to the nearest event of its kind within the
**matching tolerance** — every candidate, and a charging session at a
configured charge point too, which waits for no receipt but accepts one.
The tolerance covers the imprecision of a freely typed anchor time, not
lateness of entry; a receipt entered from a candidate carries the
candidate's time and matches without tolerance. An ambiguous match is
flagged, never guessed; a receipt whose nearest is a candidate not yet
complete is **pending**, nowhere in L1 until that candidate completes;
a receipt that meets nothing is an event of its own. The rules in full:
[receipts-format.md](receipts-format.md#matching).

**Confirmation.** How a refuelling or charging session stands towards a
receipt after matching, the L1 key `confirmation`
([l1-format.md](l1-format.md)): `receipt` when a receipt was assigned to
it, `chargepoint` when it is a session at a configured charge point
without one, `unconfirmed` while it waits for a receipt and none matched,
and `ambiguous` when receipts compete for it and nothing was assigned —
the event then names them as its `contenders`. `receipt` and `chargepoint`
are confirmed; `unconfirmed` and `ambiguous` are what *waiting for a
receipt* counts. The card shows the last three below an event's time, the
charge point as *charge point*.

**Full tank.** A refuelling receipt that says the tank was filled. Not a
precondition for consumption — only the case in which the sensor term of
the tank-to-tank formula vanishes.

## Charging

**Charge point.** A fixed charging place configured across vehicles: name,
position, radius, optionally an energy meter entity, optionally a constant
**charging power** — what a vehicle draws there while charging, the lesser
of the wallbox's setting and the vehicle's onboard charger (ADR-0038) —
and a tariff. A
session whose position lies within no charge point's radius is at a
**foreign** charge point.

**Tariff.** A price per kWh valid from a date; versioned in time, and 0 is a
valid price. Cost always uses the tariff valid at the event's time, also on
recomputation.

**Battery-side energy.** A charging session's ΔSoC × net battery
capacity: what went into the battery, estimated. A period's battery
energy consumed is the other direction, what came out (**Period**).

**Grid-side energy.** What was drawn from the grid: from a receipt, else the
charge point's meter difference, else the charging time × the charge
point's charging power (ADR-0038), else battery-side energy × the
**charging loss factor**, else nothing.

**Charging loss.** Grid-side minus battery-side energy; reported only when
the grid-side energy is observed — from a receipt, the meter or the
charging power, never from the charging loss factor — and the net battery
capacity is a parameter, and never used to calibrate that capacity, which
would be circular.

## Metrics

**Quality flag.** On every derived value, one of `measured` (from a sensor),
`receipt` (from a receipt), `estimated` (computed under an assumption) or
`incomplete` (spans a capture gap that could hide a standstill: any gap
but a bridged one for a sampled vehicle's trip, ADR-0037, one of T_still
or longer for a per-cycle trip or a charging session, ADR-0054). A value computed from several
inherits the weakest.

**Tank-to-tank consumption.** Fuel consumption over an interval between two
refuelling receipts: (level after A − level after B + litres receipted
after A up to and including B) / odometer difference. `receipt` when both
ends are full tanks, `estimated` otherwise, with an error bounded by twice
the fuel level sensor's **resolution**.

**Consumption error threshold.** The relative sensor error below which a
tank-to-tank interval is reported as *the* consumption; intervals are
extended over consecutive receipts until one qualifies.

**Period.** A calendar month, a calendar year — local to the vehicle's
time zone — or the **rolling period** (default 30 days, ending at the
stream's last line) the metrics are reported for; the **lifetime** is the
whole of capture. Purchase figures (litres
refuelled, fuel cost, grid energy, electricity cost) count what was bought
in the period; consumption figures and rates (cost per 100 km, kWh/100 km)
use what was consumed: electricity corrected for the change in SoC stock
between the period's start and end, fuel as the sum of the trips'
trip-computer figures where every trip has one, else corrected for the
change in fuel level stock likewise (ADR-0049). So a period's **battery
energy consumed** is what the battery delivered — its sessions' battery-side
energy plus the fall in SoC × net battery capacity — and exceeds its
grid energy whenever the battery holds less than at the period's start
by more than the charging losses: after a drive from a fuller battery,
and while the charge that refills it runs, which counts only once it is
complete (ADR-0033). A cost is an
amount in the instance's currency, whatever its key says ([l1-format.md](l1-format.md#files)).

**Electric energy share.** Electricity's share of the energy put in, by the
fuel's lower heating value; no assumptions, and explicitly not a distance
share.

**Electric distance share.** An estimate of the share of distance driven
electrically, from the same energies weighted by assumed efficiencies
(battery to wheel, fuel to wheel). Always `estimated`.

**Charge cycles.** Full cycle equivalents: Σ ΔSoC over charging sessions /
100 %. SoC gained outside sessions (regeneration, the engine charging) does
not count.

**Tank fills.** Full-tank equivalents: Σ litres refuelled / tank capacity.

Both counters run cumulatively from the start of capture plus a configured
starting value, and per period; across capture gaps they are lower bounds,
reported together with the number of gaps.

**Fuel at 15 °C.** A fuel delta with the fuel's thermal expansion taken
out: each of its two readings converted to the volume it would have at
15 °C, V₁₅ = V / (1 + β·(T − 15)), β the fuel's thermal expansion
coefficient and T the **filtered outside temperature** at that reading.
A refuelling's `sensor_delta_15c_l` and a trip's `delta_fuel_15c_l`
stand beside the raw `sensor_delta_l` and `delta_fuel_l` as a
plausibility figure — how much of a delta the weather can explain — and
never replace them: no consumption, metric, receipt match or
receipt/sensor check reads them (VER-08, ADR-0040). Without an outside
temperature role, or without a filtered temperature at either reading,
the figure is `null` ([derivations.md](derivations.md#fuel-at-15-c)).

**Filtered outside temperature.** The `outside_temperature` through a
first-order low-pass filter with the temperature low-pass time constant
(`temperature_tau_s`, default 3 h), run over the five time constants
before the moment asked for and restarted after a dropout or capture
gap. It stands in for the fuel's temperature in the 15 °C figures;
`vledger calc filtered-temperature` shows it for a moment (ADR-0040,
[derivations.md](derivations.md#fuel-at-15-c)).

## Parameters

**Vehicle parameters.** Tank capacity, net battery capacity, fuel type, the
two counters' starting values, the fuel level sensor's resolution and the
state of charge sensor's, the charging loss factor, the efficiencies, and
how the vehicle reports movement — sampled while driving, or once per
driving cycle (ADR-0024). Each is mandatory only when an enabled
derivation needs it.

**Sensor resolution.** What a reading of the fuel level or of the state of
charge may be off by — the sensor's uncertainty, not its display step: a
level shown to 0.1 L that errs by a litre has a resolution of 1 L
(ISSUE-0033; ADR-0025 reads the parameter so). Twice the resolution bounds
every figure read from a change of that sensor, and a figure that does
not exceed its bound is not reported as one.

**Thresholds and time constants.** T_still, the minimum move of a
position fix, the refuelling threshold, T_settle, the charging threshold (SoC fallback), the matching tolerance,
the plausibility threshold receipt/sensor, the heartbeat interval, the
outage threshold, the rolling period, the consumption error threshold, the
heating values, the thermal expansion coefficients and the temperature
low-pass time constant, the exit window around an arrival, and the
display step of the trip computer's average. All configurable per
vehicle; each requirement that uses one states its default.
