"""
Import rules of the Grafana snapshot provider, by an AST scan of the source (see horey.snapshot_contract README, section
"Contract"): R3 grafana_api imports only snapshot_contract and its own package, never the engine nor snapshot_api.

TEMP (steps B2-C2 of the snapshot refactor only): the modules of TEMP_ENGINE_IMPORTERS may import the engine while the
old snapshot code is moved out; the allowance and the temporary infrastructure_api dependency are deleted in step C2.
Offline.
"""

import tomllib
from pathlib import Path

import pytest

from horey.snapshot_contract.testing.boundaries import is_within, violations

# pylint: disable= missing-function-docstring

PACKAGE_DIR = Path(__file__).resolve().parents[1]
SOURCE_DIR = PACKAGE_DIR / "horey" / "grafana_api"
PACKAGE = "horey.grafana_api"
ENGINE = "horey.infrastructure_api.snapshot_engine"
TEMP_ENGINE_IMPORTERS = ("horey.grafana_api.snapshot", "horey.grafana_api.snapshot_storage", "horey.grafana_api.snapshot_findings",
                         "horey.grafana_api.snapshot_report", "horey.grafana_api.snapshot_compare", "horey.grafana_api.snapshot_health",
                         "horey.grafana_api.snapshot_mcp", "horey.grafana_api.snapshot_cli")


def allowed(module: str, imported: str) -> bool:
    if is_within(imported, ("horey.snapshot_api", "horey.opensearch_api")):
        return False
    if is_within(imported, ("horey.infrastructure_api",)):
        return module in TEMP_ENGINE_IMPORTERS and is_within(imported, (ENGINE,))
    return True


@pytest.mark.unit
def test_r3_grafana_api_never_imports_the_engine_or_snapshot_api() -> None:
    assert not violations(SOURCE_DIR, PACKAGE, allowed)


@pytest.mark.unit
def test_grafana_api_dependencies() -> None:
    text = (PACKAGE_DIR / "pyproject.toml").read_text(encoding="utf-8")
    dependencies = [dependency.split(">")[0].strip() for dependency in tomllib.loads(text)["project"]["dependencies"]]
    assert "horey.snapshot_contract" in dependencies
    assert "horey.snapshot_api" not in dependencies and "horey.opensearch_api" not in dependencies
    if "horey.infrastructure_api" in dependencies:
        line = next(line for line in text.splitlines() if "horey.infrastructure_api" in line)
        assert TEMP_ENGINE_IMPORTERS and "TEMP" in line, "the infrastructure_api dependency is only allowed while the TEMP allowance exists"
