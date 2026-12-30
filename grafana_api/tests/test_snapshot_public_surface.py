"""
The public surface of the Grafana snapshot modules recorded before the refactor (golden/public_surface.txt, step A0):
every name is still importable, or listed in golden/removed_surface.txt with where it went (removed on purpose); a
listed name must really be gone. Offline.
"""

import importlib
from pathlib import Path

import pytest

# pylint: disable= missing-function-docstring

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"


def importable(line: str) -> bool:
    module_name, name = line.split(": ")
    try:
        return hasattr(importlib.import_module(module_name), name)
    except ImportError:
        return False


@pytest.mark.unit
def test_every_name_is_importable_or_removed_on_purpose() -> None:
    removed = {line.split(" -> ")[0] for line in (GOLDEN_DIR / "removed_surface.txt").read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")}
    surface = (GOLDEN_DIR / "public_surface.txt").read_text(encoding="utf-8").splitlines()
    assert removed <= set(surface), "removed names come from the recorded surface"
    assert not [line for line in surface if line not in removed and not importable(line)], "a name disappeared without being listed as removed"
    assert not [line for line in removed if importable(line)], "a name listed as removed is still importable"
