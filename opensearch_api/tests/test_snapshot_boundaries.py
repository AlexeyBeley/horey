"""
Import rules of the OpenSearch REST snapshot provider, by an AST scan of the source (see horey.snapshot_contract
README, section "Contract"): R3 opensearch_api imports only snapshot_contract and its own package, never the engine,
snapshot_api, infrastructure_api nor grafana_api. Offline.
"""

import tomllib
from pathlib import Path

import pytest

from horey.snapshot_contract.testing.boundaries import is_within, violations

# pylint: disable= missing-function-docstring

PACKAGE_DIR = Path(__file__).resolve().parents[1]
SOURCE_DIR = PACKAGE_DIR / "horey" / "opensearch_api"
PACKAGE = "horey.opensearch_api"
FORBIDDEN_PACKAGES = ("horey.infrastructure_api", "horey.snapshot_api", "horey.grafana_api")


@pytest.mark.unit
def test_r3_opensearch_api_never_imports_the_engine_or_other_snapshot_packages() -> None:
    assert not violations(SOURCE_DIR, PACKAGE, lambda module, imported: not is_within(imported, FORBIDDEN_PACKAGES))


@pytest.mark.unit
def test_opensearch_api_dependencies() -> None:
    dependencies = [dependency.split(">")[0].strip()
                    for dependency in tomllib.loads((PACKAGE_DIR / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]]
    assert "horey.snapshot_contract" in dependencies
    assert not set(dependencies) & set(FORBIDDEN_PACKAGES)
