# Onboarding

*Operating manual — what a person or an agent joining ha-vledger needs to
know of this project, as autofac works it. It presumes pmtk's rules, which
`pmtk orient` states, and autofac's own, and restates neither: claiming,
branches, notes, done, identity, proposing and filing are theirs. Why this
file exists is ADR-0062 in the project's register.*

## What ha-vledger is

A vehicle ledger for Home Assistant: the `vledger` library and CLI under
`src/`, the integration under `custom_components/`, one version number for
both. What the code must do is in the register, below. What is public is
in `docs/`: the formats, the glossary, the derivations and the user guide.

## The register

Decisions, requirements, findings and the queue are records in the
private PM project `ha-vledger-pm`, kept with pmtk. Nothing of it is
mirrored in this repository.

```bash
git clone git@github.com:michael-lenz/ha-vledger-pm.git
cd ha-vledger-pm && pmtk orient
```

The rules the code keeps are requirements of four types:
`pmtk-req list --type maintainability`, and likewise `integrity`,
`process` and `documentation`. Read the relevant decisions and
requirements before changing behaviour.

A record of another register is always cited qualified, never by its bare
id: `pmtk.<id>` for a record of pmtk's own register, as in `pmtk.ADR-0108`.
A bare id is read as a record of this register.

## The checks

[developing.md](developing.md) is the manual: a venv,
`pip install -e ".[dev,ha]"`, and then

```bash
.venv/bin/python -m pytest -q                       # never a bare pytest
.venv/bin/ruff check src tests custom_components acceptance
```

Both have to be green. The package requires Python 3.13 or newer.

They are run as written, and the environment they run in is part of
them; a run that leaves any of this out reports on another suite:

- **The package installed, not put on a path.** `pip install -e` into
  the venv is what makes `vledger` importable in the acceptance tests'
  own processes and gives it the distribution metadata that
  `acceptance/test_req_0003_library_alone.py` reads. `PYTHONPATH=src`
  without the install leaves that test red (ISSUE-0151, ISSUE-0152).
- **The `ha` extra installed.** Without it `tests/ha` and the acceptance
  tests of Home Assistant are skipped rather than failed, and the run is
  green over tests it never ran (ISSUE-0122); the summary line's
  `skipped` count says how many.
- **A plain venv**, made as developing.md makes it, without
  `--system-site-packages`: that option lets the interpreter's own
  packages in beside the venv's, and a run then passes that a clean one
  fails.
- **pytest's options left as they are.** `testpaths` in `pyproject.toml`
  collects `tests` and `acceptance` both, so the one run is the whole
  suite, and a second run of `acceptance` only repeats part of it.
  Leaving out a built-in plugin, as `-p no:logging` does, breaks the
  tests that use `caplog`, such as `tests/ha/test_announce.py`.
- **The venv made in the checkout.** `.venv` is not committed, so a
  fresh checkout has none, a reviewer's or verifier's included: it is
  made there as developing.md makes it before the commands run, and the
  commands are never pointed at another Python instead.
- **The venv's own ruff**, the one the `dev` extra installs. A ruff of
  another version, such as one installed beside the system Python, may
  apply other rules and report what the project's does not
  (ISSUE-0195).
- **No `src/vledger.egg-info` mistaken for an install.** `pip install
  -e` writes that directory into the checkout; Git ignores it, and a
  later run with `PYTHONPATH=src` outside the venv finds the metadata in
  it and passes `acceptance/test_req_0003_library_alone.py`
  in a Python the package was never installed in. Only a run in the venv says what the checks say.

The whole suite is slow: under a 4-CPU quota one run has taken from
about 9 to 47 minutes, most of it in the Home Assistant tests' set-up
(ISSUE-0201). Expect a run to outlast a command that waits in the
foreground; start it so that its output is written to a file, and read
the summary line there once it ends.

## Acceptance tests

A role text written for autofac itself, such as the examiner's or the
reviewer's, names autofac's command as the product a test meets. Here the
product is met in two ways, as [developing.md](developing.md) says under
`acceptance/`:

- **The CLI**: the `vledger` command run as a program,
  `[sys.executable, "-m", "vledger.cli", …]` in a process of its own
  (`acceptance/test_req_0001_two_layers.py`).
- **The integration**: a Home Assistant that loads it from
  `custom_components/`, driven as the browser drives it — the config and
  options flows through `/api/config/config_entries/…`, the states it
  shows (`acceptance/test_req_0010_ui_configuration.py`).

Either way a test imports nothing of `vledger` or of the integration.

The user documentation a test is derived from is
[user-guide.md](user-guide.md). Where it hands a format over to a format
document — [l0-format.md](l0-format.md), [l1-format.md](l1-format.md),
[receipts-format.md](receipts-format.md) — that document is what a user
reads for the format, and a test may take key names and values from it;
its reasoning, and every other design document, stays out of what a test
rests on.

A requirement's own tests are run by their file, not by the directory:

```bash
.venv/bin/python -m pytest -q acceptance/test_req_0024_*.py
```

## The documentation

The documentation is `README.md` and every file under `docs/`. It comes
in three genres: design document, operating manual, and
[user-guide.md](user-guide.md). Each document opens by declaring its
genre, and README's table indexes all of `docs/`. What is not built yet
is marked with a status line under the H1 or with `(planned)`. A change
maintains every genre it touches and deletes, in the same change, what it
makes obsolete.

Everything committed is English (ADR-0069). Design discussion may be in
German.

## Releasing

The owner cuts every release with `scripts/release.sh`. A change to how
releases or the version work keeps the script and
[releasing.md](releasing.md) in step (REQ-0128).

## Illustrative ids

Ids in the band 9990–9999, such as `TASK-9999`, are illustrative and
never handed out.

## What an agent here cannot do

- Push a tag or cut a release: both are the owner's.
- Run the checks where its sandbox has no Python 3.13. Its branch note
  then says that the checks did not run, and a person runs them before
  the merge.
