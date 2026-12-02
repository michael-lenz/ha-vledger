# L1 on disk

*Design document — the derivation's files, as decided in ADR-0009 and,
for the periods, ADR-0014 of the project's register. This page is what a
reader of their own `l1/` needs; the reasoning is in the decisions.*

**Status:** `trips.jsonl`, `refuellings.jsonl`, `charging-sessions.jsonl`,
`periods.jsonl`, the manifest, the cursor, rebuilds, the `l1` verbs,
receipts in events, the live derivation in Home Assistant and the
exports exist.

## Files

```
<base>/vehicle-<subject>/l1/
  manifest.json              what this L1 was derived from, and by what
  trips.jsonl                one line per trip, in order of start
  charging-sessions.jsonl    one line per charging session
  refuellings.jsonl          one line per refuelling candidate
  periods.jsonl              one line per period with its metrics
```

Event files hold **completed** events only — a trip once its standstill
has elapsed, a refuelling once T_settle has elapsed after its last rise,
a session once the charging state went away (by SoC, once its run of
rises was broken) and every stream it reads has reached its end
([derivations.md](derivations.md#charging-sessions)) — one JSON object
per line, in order of `start`. Every event carries `kind` (`trip`,
`charging`, `refuelling`, `period`), `subject`, `start`, `end`, `quality`
(`measured`, `receipt`, `estimated`, `incomplete`) and `version`, then the
keys of its kind, exactly as `vledger derive …` prints them — but for a
trip's cost, which is computed whenever a trip is read and never stored
([derivations.md](derivations.md#a-trips-cost), ADR-0043). A derived
event has no id: it is named by `(kind, subject, start)`, and a receipt
that matched it is referenced by the receipt's UUID in the event.

A charging session is spelled two ways: its `kind` and its verb are
`charging` (`vledger derive charging`), its file and its export
`charging-sessions.jsonl` and `charging-sessions.csv`, while a trip's
and a refuelling's differ only by the plural (`trip`, `derive trips`,
`trips.jsonl`). Both names stay as decided, since a rename would be a
format version for a word (ADR-0071).

A key spelled `eur` — `cost_eur`, `tariff_eur_per_kwh`, `fuel_cost_eur`,
`electricity_cost_eur`, `eur_per_100km` and the other cost rates, and
`eur_per_kwh` in a charge point's `config` line — holds an amount in the
instance's currency, Home Assistant's `currency` setting, not the euro:
the keys were named when the reference instance was the only one and stay
as decided, since a rename would be a format version for a word
(ADR-0029). Nothing the integration shows spells a currency but the
instance's.

A charge point's `l1/` holds a manifest and nothing else: meter
attribution and cost are derived on the vehicle's side, which reads the
charge points' streams and config lines, and the other vehicles' streams
to know whether one of them charged at the same meter meanwhile (LAD-07).

## The manifest

```json
{"vledger": "0.6.0", "derived_at": "2026-10-10T06:00:00.000Z",
 "config": "sha256:…", "receipts": "sha256:…",
 "chargepoints": {"c9e3…": "sha256:…"},
 "through": {"trip": "2026-10-09T15:12:00.000Z"},
 "l0_through": "2026-10-10T05:59:30.000Z"}
```

`config` is the hash of the latest `config` line's object, `receipts` the
hash of `receipts.jsonl`; `chargepoints`, on a vehicle's manifest only,
the hash of every charge point's latest `config` line under the base —
what the vehicle's charging sessions read besides its own stream
(ADR-0027); `through` is, per kind, the `end` of the last detected event
written — the cursor, which an event made from a receipt alone does not
move; `l0_through` the `t` of the last L0 line read.

## Receipts in events

Refuellings and charging sessions are matched against the current
receipts on every derivation ([receipts-format.md](receipts-format.md#matching)).
Every such event carries:

| key | meaning |
|---|---|
| `receipt` | the id of the receipt it carries, or `null` |
| `confirmation` | `receipt`; `chargepoint` (a session at a configured charge point, without a receipt); `unconfirmed` (waiting for one); `ambiguous` |
| `contenders` | only when `ambiguous`: the ids of the receipts competing for it |

With a receipt, its values come first, flagged `receipt`, and the sensor
value they displaced stays beside them:

| kind | from the receipt | kept from the sensor |
|---|---|---|
| refuelling | `quantity_l`, `quantity_quality`; `price`, `unit_price`, `price_quality`; `full`, `place`, `fuel`, `note` | `sensor_delta_l`, `sensor_delta_15c_l` |
| charging | `grid_kwh`, `grid_kwh_quality` and `grid_kwh_source` all `receipt`; `cost_eur`, `cost_quality`; `place`, `provider`, `note` — and `kwh_per_pct`, `charging_loss_kwh` from the billed energy (LAD-09) | `sensor_grid_kwh`, `sensor_grid_kwh_quality`, `sensor_grid_kwh_source` |

A receipt's `total_price` is carried as `price` on a refuelling and as
`cost_eur` on a charging session, where it replaces the tariff's cost;
the attributes keep the labels 'Price' and 'Cost' (ADR-0071).

A charging session's `grid_kwh_source` is `meter`, `charge_point_power`,
`loss_factor` or `receipt`, `null` without an energy
([derivations.md](derivations.md#charging-sessions),
step 5). The value `charge_point_power` (ADR-0038), the energy from the
charge point's declared power, is spelled with an underscore although
the subject kind, its key and the confirmation value are `chargepoint`;
it stays as decided (ADR-0071).

`deviation_pct` is |receipt − sensor| / receipt × 100, and `implausible`
is `true` above `plausibility_pct` (default 15); without a sensor value
the deviation is `null` and nothing is flagged. A receipt that met no
event is an event of its own, `start` = `end` = its anchor, quality
`receipt` — unless a candidate not yet complete lies within the tolerance
of its anchor: then it is pending, and nowhere in L1 until the candidate
completes (ADR-0061).

The incremental derivation appends new refuellings and sessions only
while the current receipts stand as the files hold them — each met by the
same event, ambiguous, an event of its own, or pending, as the matching
says now; a new event near a receipt, a candidate begun near a receipt
that stood alone, or one completed or gone changes that, and it rebuilds.

## What waits for a receipt

A refuelling or charging session whose `confirmation` is `unconfirmed` or
`ambiguous` waits for a person: a receipt to enter, or one to correct.
`vledger l1 status` counts them per kind, from the event files as
written, and Home Assistant's **Waiting for a receipt** shows the same
count (ADR-0016). Between a receipt being entered and the next run of
the writer, the count can still include the event it was entered for.
`l1.is_waiting` is that test for one event, and the count, the
`vledger_candidate` event and the card's candidates all use it (ADR-0020,
ADR-0039).

## Trips

A line of `trips.jsonl` carries, beside the envelope (`kind` `trip`,
`subject`, `start`, `end`, `quality`, `version`), these keys. Its
`quality` is `measured`, or `incomplete` for a trip a capture gap makes
so ([user guide](user-guide.md#the-derivations-vledger-derive)); a
quantity's own quality is `incomplete` then too. A value that cannot be
read is `null`, and its quality with it.

| key | what |
|---|---|
| `distance_km` | the trip's distance; a measured one is the value at the end minus the last sample before the trip's first movement, or the sample at its start where a capture gap lies between ([derivations](derivations.md#trips), step 4) |
| `distance_source`, `distance_quality` | where it came from, and how good: `odometer` `measured`, `trip_counter` `measured`, `waypoints` `estimated`. `trip_counter` names the role `trip_distance` by the glossary's term, the trip counter; `odometer` and `waypoints` are spelled as the role and the key they come from (ADR-0071) |
| `start_position`, `end_position` | the fixes at both ends: `t`, `latitude`, `longitude`, and `accuracy_m` where known |
| `start_zone`, `end_zone` | the Home Assistant zones of those fixes |
| `waypoints` | every fix from the one before the start to the last, in the same shape |
| `outside_temperature_c` | the mean outside temperature over the trip |
| `delta_soc_pct`, `delta_fuel_l` | the change in state of charge and fuel level, estimates |
| `delta_fuel_15c_l` | the same fuel change at 15 °C, with an outside temperature role assigned |
| `fuel_consumed_l`, `fuel_consumed_error_l` | the litres burnt and their possible error |
| `fuel_consumed_source`, `fuel_consumed_quality` | `trip_computer` `measured`, or `fuel_level` `estimated` |
| `fuel_refuelled_l` | the litres a refuelling inside the trip added, read from the level, which the consumption from `fuel_level` adds back |
| `fuel_l_per_100km`, `fuel_l_per_100km_quality`, `fuel_l_per_100km_error_pct` | the litres on the distance, the weaker of the litres' and the distance's quality, the error as a share of the litres; all `null` where the rate cannot be told from zero |
| `battery_consumed_kwh`, `battery_consumed_quality`, `battery_consumed_error_kwh` | the energy the battery delivered, from the change in state of charge and the net battery capacity, always `estimated`; negative where the battery gained |
| `battery_kwh_per_100km`, `battery_kwh_per_100km_quality`, `battery_kwh_per_100km_error_pct` | the same rate rule as the fuel's |
| `refined_by` | `{"start": …, "end": …}`: the role that set each end, or `null` |
| `movements_while_plugged` | moving samples taken while plugged in or charging |
| `gaps` | the capture gaps inside the trip, whatever their length |

A trip that is read — by `vledger derive trips`, `vledger.read_events`
and the exports — also carries its cost, computed then and never stored
([derivations.md](derivations.md#a-trips-cost)):

| key | what |
|---|---|
| `fuel_cost_eur`, `fuel_cost_eur_quality` | the litres at the last receipt's unit price before the start |
| `electricity_cost_eur`, `electricity_cost_eur_quality` | the battery's energy at the last priced charging session's price before the start, `estimated` at best |
| `cost_eur`, `cost_eur_quality` | their sum, as good as the weaker |

## Refuellings

A line of `refuellings.jsonl` carries, beside the envelope (`kind`
`refuelling`, `subject`, `start`, `end`, `quality`, `version`), these
keys. Its `quality` is `measured` for a candidate the fuel level showed,
`incomplete` for one a capture gap crosses
([user guide](user-guide.md#the-derivations-vledger-derive)), and
`receipt` for a receipt that met no candidate, an event of its own whose
detection keys are absent. A value that cannot be read is `null`.

| key | what |
|---|---|
| `position` | the fix where the vehicle stood: `t`, `latitude`, `longitude`, and `accuracy_m` where known |
| `zone` | the Home Assistant zone of that fix |
| `level_before_l`, `level_after_l` | the fuel level before the first rise, and once T_settle has elapsed after the last; the level after is `null` where a capture gap crosses the settle time |
| `settled_at` | the time of the reading after |
| `sensor_delta_l` | the litres the level rose by, between the two readings |
| `sensor_delta_15c_l` | the same at 15 °C, with an outside temperature role assigned |
| `sensor_delta_quality` | the quality of both deltas: `estimated`, always |
| `price_suggestion` | the fuel price role's value at `start`, with that role assigned |
| `flap_opened_at` | the fuel flap's opening within the candidate, which dates a rise across a stop to the pump |

The keys a receipt adds, and the sensor values it leaves beside its own,
are those of [Receipts in events](#receipts-in-events): `receipt`,
`confirmation` and `contenders`; with a receipt `quantity_l`,
`quantity_quality`, `price`, `unit_price`, `price_quality`, `full`,
`place`, `fuel`, `note`, `deviation_pct` and `implausible`.

## Periods

`periods.jsonl` is the current answer, not a log: one line per calendar
month and per calendar year from the one capture began in to the one
holding the stream's last line, months without an event included; one
**rolling** line, the `rolling_period_d` days (30) ending at the stream's
last line; one **lifetime** line, from the first L0 line to the last.
Months and years begin at local midnight in the vehicle's `time_zone`
([l0-format.md](l0-format.md#config)), UTC without one; `start` and `end`
are UTC like every time in L1. A charge point's L1 has no periods.

Every line carries the envelope with `kind` `period`, then `period`
(`month`, `year`, `rolling`, `lifetime`) and `open`, `true` while the
period's end lies after the stream's last line. A line is named by
`(kind, subject, period, start)`.

**What a period holds.** An event belongs to the period its `start` falls
in — a receipt that met nothing, by its anchor — and to no other; nothing
is split. The fuel level and SoC are read at the period's boundaries:
the value in effect there, the reading moved forward to the end of any
trip or charging session under way across the boundary, and to the
`settled_at` of any refuelling, then back to the start of any of them
that had begun by then and is not yet an event — still charging, a trip
whose standstill has not elapsed, a per-cycle vehicle's drive under way
from its departure (ADR-0048), a session waiting for another stream, a
refuelling within T_settle, read as it stood before its first rise — but
not before the end of a completed event the one under way overlaps — so
that an event counts nowhere until it is complete, and then its distance,
energy, litres and stock change all at once (ADR-0033, ADR-0034). It
is kept within the stream — a month that began before capture is read
from capture's start, one still running at the last line. Nothing is read across a
capture gap — a restart's snapshot entry that held through the gap is a
reading at the start line, so the correction survives a restart
(ADR-0035). A sensor that is `unavailable` at a reading holds its last
number (ADR-0046). Without both readings there is no correction, and
`fuel_level_corrected` or `soc_corrected` says so. For a vehicle that has
the stock's role — `fuel_level` for fuel, `soc` (with a net battery
capacity) for the battery — a correction it lacks is missing, as where a
boundary lies inside a capture gap: every figure that rests on it is then
`null`, never the purchases or the charged energy in its place, and
`gaps` names the gap (ADR-0076). Those are `fuel_consumed_l` where it
comes from the level, `battery_kwh`, the costs per 100 km, `eur_per_100km`
and both electric shares. A vehicle without the role never had a
correction to miss: its litres consumed are the purchases, `estimated`,
its battery energy what was charged.

**The metrics.** Each comes with `<key>_quality`: the weakest of what it
was computed from, in the order `receipt`, `measured`, `estimated`,
`incomplete`; `null` beside a `null` value. The envelope's `quality` is
the weakest of the line's.

| key | what |
|---|---|
| `distance_km` | Σ the trips' distance |
| `fuel_purchased_l`, `fuel_cost_eur` | what was bought: receipt quantities and prices; an unreceipted candidate by its `sensor_delta_l` at its `price_suggestion`, `estimated`, its cost `incomplete` without a price |
| `fuel_consumed_l` | Σ the trips' `fuel_consumed_l` where every trip of the period has one from the trip computer, `measured`; else `fuel_purchased_l` + (level at start − level at end), `estimated` (ADR-0049); `null` where the level could not be read at both ends, `fuel_purchased_l` alone for a vehicle without a fuel level (ADR-0076) |
| `grid_kwh`, `electricity_cost_eur` | Σ the sessions' `grid_kwh` and `cost_eur` as they carry them — priced at the tariff of their start, never re-priced here |
| `battery_kwh` | Σ the sessions' `battery_kwh` + (SoC at start − SoC at end) × the net battery capacity — what the battery delivered, not what was charged into it, so it can exceed `grid_kwh`; `null` without a capacity, and where the SoC could not be read at both ends (ADR-0076) |
| `grid_kwh_per_100km`, `battery_kwh_per_100km` | on the whole distance, also with two energy carriers |
| `fuel_eur_per_100km` | `fuel_consumed_l` at the period's mean receipt price (Σ price / Σ litres; with no receipt in the period, the last receipt's unit price before its end), per 100 km |
| `electricity_eur_per_100km` | the electricity cost plus the SoC stock change, as grid-side kWh (× the charging loss factor) at the period's mean price per grid-side kWh, per 100 km |
| `eur_per_100km` | the two together |
| `electric_energy_share` | `battery_kwh` / (`battery_kwh` + `fuel_consumed_l` × heating value) — the share of the energy put in, not of the distance |
| `electric_distance_share` | the same weighted by the efficiencies `eta_el` and `eta_ice`; always `estimated` |
| `charge_cycles` | Σ the sessions' ΔSoC / 100 %; SoC gained outside a session does not count |
| `tank_fills` | `fuel_purchased_l` / the tank capacity; `null` without one |
| `fuel_level_corrected`, `soc_corrected` | whether the stock correction could be made; where it could not and the vehicle has the role, the figures on it are `null` |
| `fuel_consumed_source` | where `fuel_consumed_l` came from: `trip_computer` or `fuel_level` |
| `gaps` | the capture gaps overlapping the period: counts across them are lower bounds |

There are no litres per 100 km per month, year or rolling period: over a
short span the error of the consumed litres is the size of the figure, so
they price the distance. Litres per 100 km are on the lifetime line
alone, below. A rate over no distance is `null`.

**The lifetime line** counts `charge_cycles` and `tank_fills` from the
configured starting values (`charge_cycles_start`, `tank_fills_start`),
and carries the vehicle's fuel consumption:

| key | what |
|---|---|
| `consumption_l_per_100km` | (L_A − L_B + Σq) / (odometer_B − odometer_A) between two refuelling receipts A and B, Σq the receipt litres after A up to B |
| `consumption_quality` | `receipt` when both are full tanks — the level term then vanishes — else `estimated`, from the levels after both |
| `consumption_from`, `consumption_to` | the starts of A and B |
| `consumption_receipts` | how many receipts the interval spans |
| `consumption_error_pct` | 2 × `fuel_level_resolution_l` / Σq; 0 for full to full, `null` without a resolution |
| `consumption_missing` | `null` with a figure; without one, why, read from the latest two receipted refuellings, the first that holds: `no_receipt` (there is none), `one_receipt` (there is one), `unreceipted` (a refuelling without a receipt lies between them), `odometer` (missing at either, or not increased between them), `level` (not both full, and the settled level after either missing) |

The `consumption_*` keys are the fuel's tank-to-tank figure (VER-01),
beside the fuel per 100 km on the whole distance, `fuel_l_per_100km`
below (ADR-0070), and the electricity's `grid_kwh_per_100km` and
`battery_kwh_per_100km`; the keys stay as decided (ADR-0071).

The value is the latest interval whose error is below
`consumption_error_pct` (5 %), extended back over as many receipts as it
takes; full to full always qualifies. With none, the latest interval is
reported with its error rather than suppressed. An interval needs the
odometer at both ends and, unless both are full, the settled level after
both; one with an unreceipted refuelling inside it is not formed, since
no receipt states its litres. With no interval at all, every key above
is `null` but `consumption_missing`, which names why the latest chance
failed; each reason waits for the next receipted refuelling (ADR-0081).
The list of every interval is not stored:
`vledger report metrics` computes it for a span, with the mean outside
temperature over each ([user guide](user-guide.md#reports-vledger-report)).

Beside it, never in its place, the lifetime line carries the fuel
consumed per 100 km on the whole distance (ADR-0070), named as a trip's
rate is:

| key | what |
|---|---|
| `fuel_l_per_100km` | `fuel_consumed_l` / `distance_km` × 100 |
| `fuel_l_per_100km_quality` | `measured` where `fuel_consumed_source` is `trip_computer`, `estimated` where it is `fuel_level`; the weakest of the litres' and the distance's |
| `fuel_l_per_100km_error_pct` | the litres' error as a share of them: the sum of the trips' `fuel_consumed_error_l` from the trip computer, 2 × `fuel_level_resolution_l` from the level |

All three are `null` without a distance, without `fuel_level_resolution_l`
where the litres come from the level, where the level could not be read
at both ends (`fuel_level_corrected` `false`: the litres are then `null`,
or the purchases alone for a vehicle without a fuel level), or where the litres are within their error of zero and
that error over the distance exceeds 0.1 L/100 km — the rule of a trip's
rate.

## Reading

Every reader goes through the library: `l1.read` yields a kind's events
in order (`vledger l1 read`), `l1.last` its last N from the end of the
file without reading the rest (`vledger l1 read --last N`) — with
`waiting`, the last N that wait for a receipt, read whole, since how far
back they lie is not known from the end (`--last N --waiting`) —
`l1.waiting` the count above, and `l1.current_periods` the current month,
year, rolling and lifetime lines of `periods.jsonl` — per period its last
line, the one holding the stream's last line (`vledger l1 read --kind
period --current`). A torn line — one that is not JSON, the last line
cut off by a crash or such a line closed by the next append — is skipped
by all of them wherever it stands.
Home Assistant's event and metric entities read the last event of each
kind, the count and the current periods once at start and again after
every run of the writer, and show nothing else (ARC-05); the month lines,
read whole, become its external statistics. The action
`vledger.read_events`, which the Lovelace card reads through, is
`l1.last` with and without `waiting` (ADR-0039), its trips with their
cost added by `trips.with_costs` (ADR-0043).

## Who writes what

- Event files are **append-only between rebuilds**: a rebuild writes them
  whole, the incremental derivation appends an event the moment it is
  complete, flushed and synced like an L0 line. An event appended after a
  crash finds the file without its last line break and writes one before
  its own line, changing nothing already on disk: the torn line stays a
  line of its own, and every event after it still reads.
- `periods.jsonl` is **rewritten whole**, atomically, from the event files
  as written: by a rebuild into `l1.tmp/` before the swap, and by every
  incremental run after its appends, whether or not it appended anything,
  since the rolling period moves with the stream. It has no cursor and no
  entry in the manifest's `through`.
- A **rebuild replaces the directory atomically**: everything is derived
  into `l1.tmp/`, which is then renamed into place, so a reader never sees
  a half-built L1 and a crash mid-way leaves the old one.
- The manifest is rewritten after every rebuild and every incremental run.
- In Home Assistant **one writer per subject** does all three, beside
  capture and never in its way: the rebuild check once the start's
  `config` line is on disk, then an incremental run on every heartbeat and
  at most once a minute after state lines, and a rebuild whenever the
  check says so or the action `vledger.recompute` asks. Runs are
  serialised, so an incremental run never meets a rebuild; while a rebuild
  runs, capture status reads `recomputing`.

## The cursor

The incremental derivation reads the manifest's `through`, re-reads L0
from there — seeded with the last value of every role before it, so a trip
that begins right after the cursor still knows where the odometer stood —
and appends only events whose `start` is later than that kind's `through`.
An event open at the time (a trip under way) is detected again from L0
on the next run; there is no state outside L0, receipts, configuration
and L1.

`vledger l1 update` (`l1.incremental`) is that run, and it answers with
the events **new to L1**: those whose kind and `start` L1 did not hold
before. When the run has to rebuild instead — a rebuild was due, a new
event lies near enough to a receipt to change a match, or, on a per-cycle
vehicle, a movement sample that came after L0 was last read joins the
arrival of the last trip L1 holds, no departure marker lying between
(ADR-0077, point 3) — the answer is
still only what is new, not every line that differs: an event a receipt
confirmed keeps its `start` and is changed, not new. This is what Home
Assistant announces (ADR-0020); a rebuild the writer runs on its own
answers nothing.

## When L1 is rebuilt

No manifest; a manifest from another library version; a `config` hash
that is not the latest config line's; a `receipts` hash that is not the
file's; on a vehicle, a `chargepoints` entry that is not the charge
points' latest config lines' — a tariff corrected under an earlier date,
a moved radius, a meter assigned later (ADR-0027). `vledger l1 status`
says which, and exits 1.

The charge points' and the other vehicles' streams are not hashed: they
grow with every line. What keeps a session's values the same in the live
derivation and in a rebuild is that a session is complete only once
those streams have reached its end
([derivations.md](derivations.md#charging-sessions)).

## Exports

JSON Lines is the L1 of record; CSV, JSON and GPX are renderings of it,
made by `vledger export` and by the Home Assistant action `vledger.export`
from the files as they are and never by the live path (ABL-05). Both
select and render through the same two library functions, so neither can
produce what the other cannot. An export reads nothing but L1, so it is
exactly as current as L1 and a stale one is reported, not re-derived. The
verb writes where `--out` says; the action writes into the instance's
local media directory under `vledger/<vehicle>/`, one file per kind named
as its L1 file (`trips.csv`, `trips.gpx`), replaced atomically by the next
export of the kind, or a bare file name of the caller's (ADR-0017) — never
anywhere else, and only under the writer's lock, so a rebuild cannot swap
`l1/` away underneath it.

- **CSV**, one kind: a header, then a row per event in file order. The
  columns are declared per kind in the library, the envelope first, so two
  exports of a kind line up whatever they hold; a key absent from an event
  is an empty cell. A key no declaration names would follow them, sorted,
  rather than be dropped. A position becomes four columns,
  `<key>.t`, `.latitude`, `.longitude`, `.accuracy_m`; `refined_by`
  becomes `refined_by.start` and `.end`; a list of ids is one cell, ids
  separated by spaces. Values are spelled as in JSON — `true`, `41.8` —
  and `null` is empty. A trip's `waypoints` are not in it: they are the
  GPX's.
- **JSON**, one kind: one array of the events, each exactly as its line.
- **GPX 1.1**, the trips: one `trk` per trip, `name` its `start`, `desc`
  its span, quality and distance, `number` its position in the export,
  and one `trkseg` of its waypoints as `trkpt` with `time`, the fix before
  it moved first. A trip without a waypoint is a track with an empty
  segment, so the tracks count the trips.

In CSV and JSON a trip carries its cost beside its line —
`fuel_cost_eur`, `electricity_cost_eur` and `cost_eur`, each with its
`_quality` — computed from L1 as the export reads it (ADR-0043), so an
export still reads nothing but L1.

## Determinism

A stream replayed line by line with the incremental derivation after
every line yields byte-identical event files and `periods.jsonl` to one rebuild of
the whole stream. That is a test in the repository, and it runs on every real stream
that becomes a fixture.
