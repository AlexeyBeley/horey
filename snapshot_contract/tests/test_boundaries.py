"""
The contract's import rules, by an AST scan of its source: R1 standard library only, R5 no stateful logic. Offline.
"""

from pathlib import Path

import pytest

from horey.snapshot_contract.testing.boundaries import STATEFUL_MODULES, is_standard_library, is_within, violations

# pylint: disable= missing-function-docstring

SOURCE_DIR = Path(__file__).resolve().parents[1] / "horey" / "snapshot_contract"
PACKAGE = "horey.snapshot_contract"


@pytest.mark.unit
def test_r1_contract_imports_only_the_standard_library() -> None:
    assert not violations(SOURCE_DIR, PACKAGE, lambda module, imported: is_within(imported, (PACKAGE,)) or is_standard_library(imported))


@pytest.mark.unit
def test_r5_contract_has_no_stateful_logic() -> None:
    assert not violations(SOURCE_DIR, PACKAGE, lambda module, imported: imported.split(".", maxsplit=1)[0] not in STATEFUL_MODULES)


@pytest.mark.unit
def test_scan_sees_relative_and_function_level_imports(tmp_path: Path) -> None:
    package = tmp_path / "package_horey"
    (package / "sub").mkdir(parents=True)
    (package / "__init__.py").write_text("from . import sub\n")
    (package / "sub" / "__init__.py").write_text("")
    (package / "sub" / "module_horey.py").write_text(
        "from typing import TYPE_CHECKING\nfrom ..sub import other\nif TYPE_CHECKING:\n    import threading\n\n"
        "def run():\n    import time\n    return time\n")
    found = violations(package, "package_horey", lambda module, imported: imported in ("package_horey", "package_horey.sub", "typing", "typing.TYPE_CHECKING"))
    assert found == ["package_horey.sub.module_horey imports package_horey.sub.other", "package_horey.sub.module_horey imports time"]
