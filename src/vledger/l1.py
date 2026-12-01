# SPDX-License-Identifier: BSD-3-Clause
"""L1 on disk (ADR-0009): one JSON Lines file per kind of event, a
manifest saying what it was derived from, the cursor at the last completed
event, and rebuilds that swap the directory whole.

Everything here is regenerable from L0, receipts and configuration; nothing
here is a source.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

from vledger import __version__, clock, l0, layout, receipts
from vledger import config as vconfig
from vledger.layout import Subject

#: Event kind -> the file that holds it.
FILES = {
    "trip": "trips.jsonl",
    "charging": "charging-sessions.jsonl",
    "refuelling": "refuellings.jsonl",
    "period": "periods.jsonl",
}
MANIFEST = "manifest.json"

#: The derivations that exist, by kind: a function of (base, subject,
#: since) returning completed events as dicts, in order of start. Filled
#: in by the modules that derive, so this one knows no derivation itself.
DERIVATIONS: dict[str, Callable[[Path, Subject, str | None], list[dict]]] = {}

#: Per kind, the candidates begun by the stream's last line but not yet
#: complete — what a receipt may wait for (ADR-0061): a function of
#: (base, subject, since) returning them as ``start`` and ``end``, from
#: the cursor on like a derivation. Filled by the same modules that fill
#: DERIVATIONS.
PENDING: dict[str, Callable[[Path, Subject, str | None], list[dict]]] = {}

#: Per kind, whether L0 holds something new that belongs to an event L1
#: already holds, so that appending alone would no longer write what a
#: batch run writes (ADR-0077, point 3): a function of (base, subject,
#: cursor, read_from) — the kind's cursor and how far L0 had been read
#: when L1 was last written. Filled by the same modules that fill
#: DERIVATIONS.
STALE: dict[str, Callable[[Path, Subject, str, str], bool]] = {}

#: The periods (ADR-0014, point 6): a function of (base, subject, events by
#: kind) returning every line of periods.jsonl. Not an event kind — no
#: cursor, no append — so it is called last, by both writers, rather than
#: registered among the derivations. Set by vledger.periods.
PERIODS: Callable[[Path, Subject, dict[str, list[dict]]], list[dict]] | None = None


def l1_dir(base: Path, subject: Subject) -> Path:
    return layout.subject_dir(base, subject) / "l1"


def path_of(base: Path, subject: Subject, kind: str) -> Path:
    return l1_dir(base, subject) / FILES[kind]


# --- what L1 was derived from ------------------------------------------

def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def latest_config(base: Path, subject: Subject) -> dict | None:
    """The object of the latest ``config`` line, or None without one. Read
    from the newest month file backwards (ISSUE-0012): the live writer
    asks on every run, and the answer must not cost the whole stream."""
    line = l0.last_line(base, subject, kind="config")
    return None if line is None else line["config"]


def config_hash(base: Path, subject: Subject) -> str | None:
    """The hash of the latest config line's object, or None without one."""
    latest = latest_config(base, subject)
    if latest is None:
        return None
    return _sha(json.dumps(latest, sort_keys=True, ensure_ascii=False).encode("utf-8"))


def receipts_hash(base: Path, subject: Subject) -> str:
    p = layout.receipts_file(base, subject)
    return _sha(p.read_bytes() if p.is_file() else b"")


def chargepoint_hashes(base: Path) -> dict[str, str]:
    """Per charge point under ``base`` with a config line, the hash of its
    latest config line's object: what a vehicle's charging sessions read
    besides the vehicle's own stream (ADR-0027, point 1)."""
    out = {}
    for subject in layout.subjects(base):
        if subject.kind == "chargepoint":
            h = config_hash(base, subject)
            if h is not None:
                out[subject.id] = h
    return out


def l0_through(base: Path, subject: Subject) -> str | None:
    """The ``t`` of the stream's last line: the newest month file's last
    line, since a line lands in the file its own ``t`` names."""
    line = l0.last_line(base, subject)
    return None if line is None else line["t"]


# --- the manifest ------------------------------------------------------

def read_manifest(base: Path, subject: Subject) -> dict | None:
    p = l1_dir(base, subject) / MANIFEST
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def manifest_of(base: Path, subject: Subject, through: dict[str, str]) -> dict:
    """What L1 was derived from, and by what (ADR-0009, point 2): the
    library's version, the hashes of the latest config line and of the
    receipts — and, for a vehicle, of every charge point's latest config
    line (ADR-0027, point 1) — the cursor per kind, and how far L0 was read."""
    manifest = {
        "vledger": __version__,
        "derived_at": clock.to_text(clock.now()),
        "config": config_hash(base, subject),
        "receipts": receipts_hash(base, subject),
    }
    if subject.kind == "vehicle":
        manifest["chargepoints"] = chargepoint_hashes(base)
    manifest["through"] = dict(sorted(through.items()))
    manifest["l0_through"] = l0_through(base, subject)
    return manifest


def write_manifest(base: Path, subject: Subject, through: dict[str, str]) -> dict:
    """Rewrite the manifest atomically, after an incremental run."""
    manifest = manifest_of(base, subject, through)
    d = l1_dir(base, subject)
    d.mkdir(parents=True, exist_ok=True)
    _write_atomic(d / MANIFEST, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    return manifest


def rebuild_due(base: Path, subject: Subject) -> str | None:
    """Why L1 has to be rebuilt from scratch (ABL-08), or None if it is current."""
    m = read_manifest(base, subject)
    if m is None:
        return "no manifest"
    if m.get("vledger") != __version__:
        return f"derived by vledger {m.get('vledger')}, this is {__version__}"
    if m.get("config") != config_hash(base, subject):
        return "the configuration changed"
    if m.get("receipts") != receipts_hash(base, subject):
        return "the receipts changed"
    if subject.kind == "vehicle" and m.get("chargepoints") != chargepoint_hashes(base):
        return "a charge point's configuration changed"
    return None


# --- reading and writing events ----------------------------------------

def read(base: Path, subject: Subject, kind: str) -> Iterator[dict]:
    """A kind's events in file order; a torn line is skipped.

    A torn line is one that is not JSON: the last line, cut off by a crash,
    or such a line that :func:`append` closed with a line break before the
    next event, so that every event after the crash still reads (REQ-0029),
    as in L0 and the receipts."""
    p = path_of(base, subject, kind)
    if not p.is_file():
        return
    for _number, text, _last in l0._raw_lines(p):
        try:
            yield json.loads(text)
        except json.JSONDecodeError:
            continue


#: How far back :func:`last` reads at a time.
_TAIL_CHUNK = 64 * 1024


def last(base: Path, subject: Subject, kind: str, n: int = 1, *,
         waiting: bool = False) -> list[dict]:
    """The last ``n`` events of a kind, in order of start, read from the
    end of the file rather than the whole of it (ADR-0016, point 8). A
    torn line is skipped wherever it stands, as :func:`read` skips it, and
    counts for none of the ``n``. With ``waiting``, the last ``n`` of those
    :func:`is_waiting` holds true for (ADR-0039, point 4) — read whole, as :func:`waiting` reads them: how far back
    they lie is not known from the end, and a vehicle's refuellings and
    charging sessions are a few lines a week."""
    p = path_of(base, subject, kind)
    if n < 1 or not p.is_file():
        return []
    if waiting:
        return [e for e in read(base, subject, kind) if is_waiting(e)][-n:]
    with open(p, "rb") as f:
        data, pos = b"", f.seek(0, os.SEEK_END)
        while True:
            # The first line in the buffer may be cut off by the chunk's
            # start, so it is read only once the file's start is reached.
            parts = data.split(b"\n")
            if pos > 0:
                parts = parts[1:]
            out: list[dict] = []
            for text in parts:
                try:
                    out.append(json.loads(text.decode("utf-8", errors="replace")))
                except json.JSONDecodeError:
                    continue             # torn, or the empty tail
            if len(out) >= n or pos == 0:
                return out[-n:]
            step = min(_TAIL_CHUNK, pos)
            pos -= step
            f.seek(pos)
            data = f.read(step) + data


#: The lines of periods.jsonl that are current (ADR-0018, point 1).
CURRENT = ("month", "year", "rolling", "lifetime")


def current_periods(base: Path, subject: Subject) -> dict[str, dict | None]:
    """The current month, year, rolling and lifetime lines of
    ``periods.jsonl``: per period, its last line — the one holding the
    stream's last line, judged by the stream, never the clock — or None
    without one (ADR-0018, point 1). The file is a few hundred lines a
    decade, so it is read whole."""
    out: dict[str, dict | None] = dict.fromkeys(CURRENT)
    for line in read(base, subject, "period"):
        if line.get("period") in out:
            out[line["period"]] = line
    return out


#: The confirmations that wait for a person (ADR-0016, point 4).
WAITING = ("unconfirmed", "ambiguous")


def is_waiting(event: dict) -> bool:
    """Whether an event waits for a person to enter or settle a receipt —
    the one test behind the count and the ``vledger_candidate`` event
    (ADR-0020, point 6)."""
    return event.get("kind") in receipts.EVENT_KINDS and event.get("confirmation") in WAITING


def waiting(base: Path, subject: Subject) -> dict[str, dict[str, int]]:
    """Per event kind that takes a receipt, how many events L1 holds that
    wait for one: ``{"refuelling": {"unconfirmed": 2, "ambiguous": 0}, …}``."""
    out = {}
    for kind in receipts.EVENT_KINDS:
        counts = dict.fromkeys(WAITING, 0)
        for e in read(base, subject, kind):
            if is_waiting(e):
                counts[e["confirmation"]] += 1
        out[kind] = counts
    return out


def encode(event: dict) -> str:
    return json.dumps(event, ensure_ascii=False, separators=(",", ":"))


def append(base: Path, subject: Subject, event: dict) -> Path:
    """One completed event, whole, flushed and synced — like an L0 line. A
    file a crash left without its last line break gets one before the
    event, so the torn line stays a line of its own, which readers skip,
    and the event is not glued onto it (REQ-0029)."""
    p = path_of(base, subject, event["kind"])
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a+b") as f:
        text = encode(event).encode("utf-8") + b"\n"
        if f.tell() > 0:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                text = b"\n" + text
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    return p


def write_kind(base: Path, subject: Subject, kind: str, events: list[dict]) -> Path:
    """Replace one kind's file whole, atomically."""
    p = path_of(base, subject, kind)
    p.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(p, "".join(encode(e) + "\n" for e in events))
    return p


def through_of(events: list[dict], previous: str | None = None) -> str | None:
    """The cursor after these events: the latest end of a detected one."""
    best = previous
    for e in events:
        if receipts.is_own(e):
            continue    # the cursor follows the stream, not what a person typed
        if best is None or clock.parse(e["end"]) > clock.parse(best):
            best = e["end"]
    return best


# --- derivation with receipts (ADR-0013) ---------------------------------

def thresholds(base: Path, subject: Subject) -> dict:
    """The thresholds of the latest config line, over the defaults of its
    fuel."""
    return vconfig.thresholds_of(latest_config(base, subject))


def kinds(base: Path, subject: Subject) -> list[str]:
    """The kinds L1 holds: every derivation, and a receipt kind whose
    receipts exist even before its derivation does — a receipt that meets
    nothing is an event of its own (BEL-06). A charge point's L1 is a
    manifest and nothing else in v1 (ADR-0009, 1): its meter and cost are
    derived on the vehicle's side (ISSUE-0010)."""
    if subject.kind != "vehicle":
        return []
    out = list(DERIVATIONS)
    led = None
    for kind in receipts.EVENT_KINDS:
        if kind not in out:
            led = led or receipts.ledger(base, subject)
            if led.current(kind):
                out.append(kind)
    return out


def detected(base: Path, subject: Subject, kind: str, since: str | None = None) -> list[dict]:
    """One kind's events as its derivation detects them, before any receipt."""
    d = DERIVATIONS.get(kind)
    return d(base, subject, since) if d else []


def pending(base: Path, subject: Subject, kind: str, since: str | None = None) -> list[dict]:
    """One kind's candidates begun but not yet complete, as ``start`` and
    ``end``: what a receipt waits for rather than standing in for (ADR-0061)."""
    p = PENDING.get(kind)
    return p(base, subject, since) if p else []


def derive(base: Path, subject: Subject, kind: str) -> list[dict]:
    """One kind's events as L1 holds them: for refuellings and charging
    sessions, matched against the current receipts (ADR-0013, 4), a
    receipt waiting for a candidate not yet complete held back (ADR-0061)."""
    events = detected(base, subject, kind)
    if kind not in receipts.EVENT_KINDS:
        return events
    thr = thresholds(base, subject)
    return receipts.apply(kind, events, receipts.ledger(base, subject).current(kind),
                          tolerance_s=thr["matching_tolerance_s"],
                          plausibility_pct=thr["plausibility_pct"],
                          pending=pending(base, subject, kind))


def _receipts_stale(base: Path, subject: Subject, kind: str, new: list[dict],
                    cursor: str | None) -> bool:
    """Whether the kind's file, with ``new`` appended, would no longer say
    of every current receipt what the matching says now: met by which
    event, ambiguous, an event of its own, or pending (ADR-0061). A new
    event near a receipt, a candidate begun near a receipt that stood
    alone, one completed or gone — appending alone would then differ from
    a batch run, so the caller rebuilds."""
    if kind not in receipts.EVENT_KINDS:
        return False
    current = receipts.ledger(base, subject).current(kind)
    if not current:
        return False
    on_disk = list(read(base, subject, kind))
    detected_ = [e for e in on_disk if not receipts.is_own(e)] + new
    m = receipts.match(current, detected_, thresholds(base, subject)["matching_tolerance_s"],
                       pending(base, subject, kind, cursor))
    carried = {(e["start"], e["receipt"]) for e in on_disk
               if e.get("receipt") and not receipts.is_own(e)}
    contending = {(e["start"], rid) for e in on_disk for rid in e.get("contenders") or []}
    own = {e["receipt"] for e in on_disk if receipts.is_own(e)}
    return (carried != {(detected_[i]["start"], rid) for i, rid in m.assigned.items()}
            or contending != {(detected_[i]["start"], rid) for i, ids in m.contenders.items() for rid in ids}
            or own != set(m.own))


# --- rebuild and incremental -------------------------------------------

def rebuild(base: Path, subject: Subject) -> dict:
    """Derive everything into l1.tmp/, then swap it into place (ADR-0009, 2).

    A reader never sees a half-built L1; a crash mid-way leaves the old one.
    """
    final = l1_dir(base, subject)
    tmp = final.with_name("l1.tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    through: dict[str, str] = {}
    derived: dict[str, list[dict]] = {}
    for kind in kinds(base, subject):
        events = derived[kind] = derive(base, subject, kind)
        (tmp / FILES[kind]).write_text("".join(encode(e) + "\n" for e in events), encoding="utf-8")
        t = through_of(events)
        if t:
            through[kind] = t
    lines = _periods(base, subject, derived)
    if lines is not None:
        (tmp / FILES["period"]).write_text("".join(encode(e) + "\n" for e in lines), encoding="utf-8")
    # The manifest goes into the temporary directory too, so the swap is one act.
    manifest = manifest_of(base, subject, through)
    (tmp / MANIFEST).write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    old = final.with_name("l1.old")
    if old.exists():
        shutil.rmtree(old)
    if final.exists():
        os.rename(final, old)
    os.rename(tmp, final)
    if old.exists():
        shutil.rmtree(old)
    return manifest


def incremental(base: Path, subject: Subject) -> dict[str, list[dict]]:
    """What the live path does: rebuild if due, else derive from each
    kind's cursor and append only the events that start after it
    (ADR-0009, 3). Returns the events new to L1, per kind: those whose
    kind and ``start`` it did not hold before. After a fallback to a
    rebuild that is not every line that differs — an event a receipt
    has since confirmed is changed, not new (ADR-0020, point 2). It
    falls back to one too when a late report belongs to an event L1
    already holds (:data:`STALE`, ADR-0077, point 3)."""
    if rebuild_due(base, subject):
        return _rebuild_and_diff(base, subject)
    manifest = read_manifest(base, subject) or {}
    through = dict(manifest.get("through") or {})
    read_from = manifest.get("l0_through")
    found: dict[str, list[dict]] = {}
    for kind in (k for k in kinds(base, subject) if k in DERIVATIONS):
        cursor = through.get(kind)
        stale = STALE.get(kind)
        if stale and cursor and read_from and stale(base, subject, cursor, read_from):
            return _rebuild_and_diff(base, subject)
        found[kind] = [e for e in detected(base, subject, kind, cursor)
                       if cursor is None or clock.parse(e["start"]) > clock.parse(cursor)]
        if _receipts_stale(base, subject, kind, found[kind], cursor):
            return _rebuild_and_diff(base, subject)
    added: dict[str, list[dict]] = {}
    for kind, new in found.items():
        cursor = through.get(kind)
        if kind in receipts.EVENT_KINDS:
            # No receipt meets these (_receipts_stale said so).
            new = [receipts.apply(kind, [e], [], tolerance_s=0, plausibility_pct=0)[0]
                   for e in new]
        for e in new:
            append(base, subject, e)
        added[kind] = new
        t = through_of(new, cursor)
        if t:
            through[kind] = t
    # Every run, appended or not: the rolling period moves with L0.
    write_periods(base, subject)
    write_manifest(base, subject, through)
    return added


def _periods(base: Path, subject: Subject, events: dict[str, list[dict]]) -> list[dict] | None:
    """The lines of periods.jsonl, or None where there is no such file — a
    charge point's L1 holds none (ADR-0009, 1)."""
    if PERIODS is None or subject.kind != "vehicle":
        return None
    return PERIODS(base, subject, events)


def write_periods(base: Path, subject: Subject) -> Path | None:
    """Rewrite periods.jsonl whole, atomically, from the event files as
    they are on disk (ADR-0009, 2; ADR-0014, 6)."""
    lines = _periods(base, subject, {k: list(read(base, subject, k)) for k in kinds(base, subject)})
    return None if lines is None else write_kind(base, subject, "period", lines)


def _rebuild_and_diff(base: Path, subject: Subject) -> dict[str, list[dict]]:
    before = {k: {e["start"] for e in read(base, subject, k)} for k in kinds(base, subject)}
    rebuild(base, subject)
    return {k: [e for e in read(base, subject, k) if e["start"] not in before.get(k, set())]
            for k in kinds(base, subject)}


def clean(base: Path, subject: Subject) -> bool:
    """Delete L1 — it is regenerable (ABL-05)."""
    d = l1_dir(base, subject)
    if not d.exists():
        return False
    shutil.rmtree(d)
    return True
