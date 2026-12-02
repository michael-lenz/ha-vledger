# SPDX-License-Identifier: BSD-3-Clause
"""The lint command names every directory of Python the checks run
(ISSUE-0112): wherever ``ruff check`` is written — CI, the release script,
the manuals — it names the same paths, acceptance/ among them, so that no
test root goes unlinted."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PATHS = ["src", "tests", "custom_components", "acceptance"]

FILES = [
    ".github/workflows/tests.yml",
    ".github/workflows/release.yml",
    "scripts/release.sh",
    "README.md",
    "docs/developing.md",
    "docs/releasing.md",
    "docs/onboarding.md",
]

COMMAND = re.compile(r"ruff\S*\s+check\s+([\w/ ]+)")


def test_every_ruff_command_names_every_python_directory():
    found = 0
    for name in FILES:
        for line in (ROOT / name).read_text().splitlines():
            match = COMMAND.search(line)
            if match is None:
                continue
            found += 1
            paths = match.group(1).split()
            assert paths == PATHS, f"{name}: {line.strip()}"
    assert found >= len(FILES)


def test_the_named_paths_are_the_directories_that_hold_python():
    for path in PATHS:
        assert (ROOT / path).is_dir(), path
        assert any((ROOT / path).rglob("*.py")), path
