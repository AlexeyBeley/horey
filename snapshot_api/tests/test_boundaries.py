"""
Import rules around horey.snapshot_api, by an AST scan of the sources (see horey.snapshot_contract README, section
"Contract"): R4 only snapshot_api imports the engine together with providers (the engine itself never imports a
provider - R2 - and the providers never import the engine - R3 - so the rest of infrastructure_api is checked here);
snapshot_api never imports horey.mcp at run time (the registry is passed in). Offline.
"""

from pathlib import Path

import pytest

from horey.snapshot_contract.testing.boundaries import is_within, module_imports, violations

# pylint: disable= missing-function-docstring

REPO_DIR = Path(__file__).resolve().parents[2]
ENGINE = "horey.infrastructure_api.snapshot_engine"
PROVIDERS = ("horey.grafana_api", "horey.opensearch_api", "horey.infrastructure_api.opensearch_aws_snapshot")


@pytest.mark.unit
def test_r4_only_snapshot_api_imports_the_engine_together_with_providers() -> None:
    imports = module_imports(REPO_DIR / "infrastructure_api" / "horey" / "infrastructure_api", "horey.infrastructure_api")
    both = [module for module, imported in imports.items() if not is_within(module, (ENGINE, *PROVIDERS))
            and any(is_within(name, (ENGINE,)) for name in imported) and any(is_within(name, PROVIDERS) for name in imported)]
    assert not both


@pytest.mark.unit
def test_snapshot_api_never_imports_horey_mcp() -> None:
    source_dir = REPO_DIR / "snapshot_api" / "horey" / "snapshot_api"
    assert not violations(source_dir, "horey.snapshot_api", lambda module, imported: not is_within(imported, ("horey.mcp",)))
