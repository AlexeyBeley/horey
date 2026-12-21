"""
Import rules of the snapshot engine and the infrastructure_api providers, by an AST scan of the source (see
horey.snapshot_contract README, section "Contract"): R2 the engine imports only snapshot_contract, h_logger and the
standard library; R3 the AWS provider never imports the engine nor snapshot_api; infrastructure_api never imports the
other providers nor snapshot_api. Offline.
"""

import tomllib
from pathlib import Path

import pytest

from horey.snapshot_contract.testing.boundaries import is_standard_library, is_within, module_imports, violations

# pylint: disable= missing-function-docstring

PACKAGE_DIR = Path(__file__).resolve().parents[2]
SOURCE_DIR = PACKAGE_DIR / "horey" / "infrastructure_api"
PACKAGE = "horey.infrastructure_api"
ENGINE = "horey.infrastructure_api.snapshot_engine"
# The modules of the AWS snapshot provider (R3).
PROVIDER_MODULES = ("horey.infrastructure_api.opensearch_aws_snapshot",)
FORBIDDEN_PACKAGES = ("horey.grafana_api", "horey.opensearch_api", "horey.snapshot_api")


@pytest.mark.unit
def test_r2_engine_imports_only_the_contract_h_logger_and_the_standard_library() -> None:
    allowed = (ENGINE, PACKAGE, "horey.snapshot_contract", "horey.h_logger")
    found = violations(SOURCE_DIR / "snapshot_engine", ENGINE, lambda module, imported: is_within(imported, allowed) or is_standard_library(imported))
    assert not found


@pytest.mark.unit
def test_r2_importing_the_engine_does_not_load_aws_api() -> None:
    init_imports = module_imports(SOURCE_DIR, PACKAGE)[PACKAGE]
    assert init_imports <= {"importlib.metadata", "importlib.metadata.PackageNotFoundError", "importlib.metadata.version"}


@pytest.mark.unit
def test_r3_aws_provider_never_imports_the_engine_or_snapshot_api() -> None:
    def allowed(module: str, imported: str) -> bool:
        return not is_within(module, PROVIDER_MODULES) or not is_within(imported, (ENGINE, "horey.snapshot_api"))

    assert not violations(SOURCE_DIR, PACKAGE, allowed)


@pytest.mark.unit
def test_infrastructure_api_never_imports_the_other_providers_or_snapshot_api() -> None:
    assert not violations(SOURCE_DIR, PACKAGE, lambda module, imported: not is_within(imported, FORBIDDEN_PACKAGES))
    dependencies = tomllib.loads((PACKAGE_DIR / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    assert not [dependency for dependency in dependencies if dependency.split(">")[0].split("=")[0].strip() in FORBIDDEN_PACKAGES]
