"""
Nothing is copied between the snapshot packages: a function, class or module constant the snapshot contract or the
engine defines is not defined again by a provider (horey.grafana_api, horey.opensearch_api, the AWS provider of
horey.infrastructure_api): what moved into the contract and the engine was moved, never copied (decision D2), and a
provider takes those names from where they live. By an AST scan of the sources in the repository. Offline.
"""

import ast
from pathlib import Path

import pytest

# pylint: disable= missing-function-docstring

REPOSITORY = Path(__file__).resolve().parents[2]
SHARED = {"horey.snapshot_contract": REPOSITORY / "snapshot_contract" / "horey" / "snapshot_contract",
          "horey.infrastructure_api.snapshot_engine": REPOSITORY / "infrastructure_api" / "horey" / "infrastructure_api" / "snapshot_engine"}
PROVIDERS = {"horey.grafana_api": REPOSITORY / "grafana_api" / "horey" / "grafana_api",
             "horey.opensearch_api": REPOSITORY / "opensearch_api" / "horey" / "opensearch_api",
             "horey.infrastructure_api.opensearch_aws_snapshot": REPOSITORY / "infrastructure_api" / "horey" / "infrastructure_api" / "opensearch_aws_snapshot"}
# Names every module defines with its own meaning.
OWN_NAMES = frozenset({"logger", "__version__"})


def definitions(directory: Path) -> dict[str, list[str]]:
    """
    The module-level names a source tree defines (functions, classes, assignments) and the files defining them.
    """

    ret: dict[str, list[str]] = {}
    for path in sorted(directory.rglob("*.py")):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names = [node.name]
            elif isinstance(node, ast.Assign):
                names = [target.id for target in node.targets if isinstance(target, ast.Name)]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names = [node.target.id]
            else:
                names = []
            for name in names:
                ret.setdefault(name, []).append(str(path.relative_to(REPOSITORY)))
    return ret


@pytest.mark.unit
def test_the_sources_are_found() -> None:
    for package, directory in {**SHARED, **PROVIDERS}.items():
        assert directory.is_dir(), package
    assert {"FakeClock", "json_sha256", "PROBLEM_CLASSIFICATIONS"} <= set(definitions(SHARED["horey.snapshot_contract"]))
    assert "GrafanaSnapshotProvider" in definitions(PROVIDERS["horey.grafana_api"])


@pytest.mark.unit
def test_no_provider_defines_a_name_of_the_contract_or_the_engine() -> None:
    shared: dict[str, list[str]] = {}
    for directory in SHARED.values():
        for name, files in definitions(directory).items():
            shared.setdefault(name, []).extend(files)
    repeated = {f"{provider}: {name}": {"provider": files, "defined in": shared[name]}
                for provider, directory in PROVIDERS.items() for name, files in definitions(directory).items() if name in shared and name not in OWN_NAMES}
    assert not repeated, f"import these names from the contract or the engine instead of defining them again: {repeated}"
