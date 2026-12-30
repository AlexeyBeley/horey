"""
Import-boundary checks for the snapshot packages: an AST scan of a package's source (not its tests) listing what each
module imports, so a test can assert the rules of the contract (README.md):

    R1 snapshot_contract imports only the standard library.
    R2 the engine imports only snapshot_contract, h_logger and the standard library; never a provider.
    R3 a provider imports only snapshot_contract and its own package; never the engine, never snapshot_api.
    R4 only snapshot_api imports the engine together with providers.
    R5 the contract holds no stateful logic (threads, storage, clocks).

Imports under "if TYPE_CHECKING:" are left out: they never run.
"""

import ast
import sys
from pathlib import Path
from typing import Callable, Iterable

# Standard library modules the contract must not use (R5): threads, processes, files, the clock, the network.
STATEFUL_MODULES = frozenset({"threading", "concurrent", "multiprocessing", "asyncio", "time", "tempfile", "shutil", "os", "sqlite3",
                              "socket", "subprocess", "fcntl", "signal", "selectors"})


def is_standard_library(module: str) -> bool:
    """
    Whether a module belongs to the standard library.

    :param module: absolute module name, e.g. "concurrent.futures"
    :return:
    """

    return module.split(".", maxsplit=1)[0] in sys.stdlib_module_names


def _is_type_checking_block(node: ast.AST) -> bool:
    """
    "if TYPE_CHECKING:" or "if typing.TYPE_CHECKING:".

    :param node:
    :return:
    """

    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


def _imported_names(node: ast.AST, module: str, is_package: bool) -> list[str]:
    """
    The absolute module names an import statement imports ("from a import b" counts as a and a.b).

    :param node:
    :param module: the importing module
    :param is_package: the importing module is a package (__init__.py)
    :return:
    """

    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []
    base = node.module or ""
    if node.level:
        parts = module.split(".")
        anchor = parts if is_package else parts[:-1]
        anchor = anchor[:len(anchor) - (node.level - 1)] if node.level > 1 else anchor
        base = ".".join(anchor + ([base] if base else []))
    return [base] + [f"{base}.{alias.name}" for alias in node.names if alias.name != "*"]


def _walk_runtime(node: ast.AST) -> Iterable[ast.AST]:
    """
    Every node, the bodies of "if TYPE_CHECKING:" left out.

    :param node:
    :return:
    """

    for child in ast.iter_child_nodes(node):
        if _is_type_checking_block(child):
            for orelse in child.orelse:  # type: ignore[attr-defined]
                yield orelse
                yield from _walk_runtime(orelse)
            continue
        yield child
        yield from _walk_runtime(child)


def module_imports(source_dir: str | Path, package: str) -> dict[str, set[str]]:
    """
    What every module of a package source tree imports at run time.

    :param source_dir: the package directory, e.g. <repo>/grafana_api/horey/grafana_api
    :param package: its module name, e.g. "horey.grafana_api"
    :return: {module name: absolute names of the imported modules}
    """

    source_dir = Path(source_dir)
    ret: dict[str, set[str]] = {}
    for path in sorted(source_dir.rglob("*.py")):
        relative = path.relative_to(source_dir).with_suffix("")
        parts = [part for part in relative.parts if part != "__init__"]
        module = ".".join([package, *parts])
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        names: set[str] = set()
        for node in _walk_runtime(tree):
            names.update(_imported_names(node, module, path.name == "__init__.py"))
        ret[module] = names
    return ret


def violations(source_dir: str | Path, package: str, allowed: Callable[[str, str], bool]) -> list[str]:
    """
    The imports a rule does not allow.

    :param source_dir: see module_imports
    :param package:
    :param allowed: (importing module, imported module) -> whether the import is allowed
    :return: e.g. ["horey.grafana_api.snapshot imports horey.snapshot_api"]
    """

    return [f"{module} imports {imported}" for module, imported_modules in sorted(module_imports(source_dir, package).items())
            for imported in sorted(imported_modules) if not allowed(module, imported)]


def is_within(module: str, prefixes: Iterable[str]) -> bool:
    """
    Whether a module is one of the prefixes or below one.

    :param module:
    :param prefixes: e.g. ("horey.snapshot_contract",)
    :return:
    """

    return any(module == prefix or module.startswith(f"{prefix}.") for prefix in prefixes)
