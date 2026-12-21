"""
Golden tests of the snapshot feature against the fake Grafana (see tests/golden/__init__.py): every file a snapshot and a
comparison write, the summaries, the health check, every snapshot MCP tool output, the CLI output and the snapshot tool
listing, plus the inventory of the public snapshot names and a snapshot written by an earlier horey version. Offline.

A behavior change makes these fail with a diff; update the golden files only on purpose (HOREY_UPDATE_GOLDENS=1).
"""

import ast
import asyncio
import datetime
import importlib
import itertools
import json
import os
import re
import secrets
import shutil
from pathlib import Path
from typing import Any

import pytest
from golden import GOLDEN_DIR, UPDATE_VARIABLE, assert_golden, render_directory, render_json
from grafana_fake import (NOW, URL, FakeClock, FakeGrafana, fixture_clock, fixture_fake, fixture_storage,  # pylint: disable= unused-import
                          snapshotter)
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from horey.grafana_api.mcp_tools import register_mcp_tools
from horey.grafana_api.snapshot import SnapshotClock, SnapshotOptions
from horey.grafana_api.snapshot_cli import main
from horey.grafana_api.snapshot_compare import SnapshotComparator
from horey.grafana_api.snapshot_health import health_check
from horey.grafana_api.snapshot_report import health_report
from horey.grafana_api.snapshot_storage import SnapshotStorage
from horey.mcp.mcp_tools_registry import MCPToolsRegistry
from horey.snapshot_contract import timeutil

# pylint: disable= missing-function-docstring, unused-argument, redefined-outer-name

LEGACY_DIR = GOLDEN_DIR / "legacy_snapshot"
LEGACY_VARIABLE = "HOREY_WRITE_LEGACY_SNAPSHOT"
PUBLIC_MODULES = ("snapshot", "snapshot_capture", "snapshot_cli", "snapshot_compare", "snapshot_findings", "snapshot_fingerprint", "snapshot_health",
                  "snapshot_mcp", "snapshot_report", "snapshot_storage", "snapshot_windows", "mcp_formatting", "time_utils")
SNAPSHOT_TOOL_PREFIX = "grafana_api_snapshot_"


@pytest.fixture(autouse=True)
def deterministic_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    """Snapshot ids end with secrets.token_hex(3): a counter instead."""
    counter = itertools.count(1)
    monkeypatch.setattr(secrets, "token_hex", lambda nbytes=None: f"{next(counter):06x}")


def freeze_time(monkeypatch: pytest.MonkeyPatch, wall: datetime.datetime = NOW) -> dict[str, Any]:
    """The default SnapshotClock of the MCP tools and the CLI: a fixed now, a monotonic clock that does not move."""
    state: dict[str, Any] = {"wall": wall}
    monkeypatch.setattr(SnapshotClock, "now", lambda self: state["wall"])
    monkeypatch.setattr(SnapshotClock, "monotonic", lambda self: 1000.0)
    monkeypatch.setattr(SnapshotClock, "sleep", lambda self, seconds: None)
    monkeypatch.setattr(timeutil, "utc_now", lambda: state["wall"])
    return state


def replacements(storage: SnapshotStorage) -> dict[str, str]:
    """The storage directory and its creation time."""
    ret = {str(storage.root): "<root>"}
    if storage.created_at():
        ret[str(storage.created_at())] = "<storage_created>"
    return ret


def render_snapshot(storage: SnapshotStorage, snapshot: Any) -> str:
    """A snapshot's summary and every file."""
    values = replacements(storage)
    return "### summary\n" + render_json(snapshot.summary(), values) + "\n### files\n" + render_directory(storage.snapshot_path(snapshot.id), values)


def render_comparison(storage: SnapshotStorage, comparison: Any) -> str:
    """A comparison's verdict and files."""
    values = replacements(storage)
    return (f"### verdict {comparison.verdict}, partial {comparison.partial}\n### files\n"
            + render_directory(storage.comparison_path(comparison.id), values))


def replay(storage: SnapshotStorage, clock: FakeClock, baseline: Any, **options: Any) -> Any:
    clock.wall = NOW + datetime.timedelta(hours=2)
    return snapshotter(storage, clock).create("after-upgrade", SnapshotOptions(**options), baseline_id=baseline.id)


@pytest.fixture(name="baseline")
def fixture_baseline(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> Any:
    return snapshotter(storage, clock).create("before-upgrade", SnapshotOptions())


@pytest.mark.unit
def test_golden_complete_create(storage: SnapshotStorage, baseline: Any) -> None:
    assert baseline.status == "complete"
    assert_golden("create_complete.txt", render_snapshot(storage, baseline))


@pytest.mark.unit
def test_golden_resumed_create(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.seconds_per_request = 1.0
    snapshotter_ = snapshotter(storage, clock)
    snapshot = snapshotter_.create("resumed", SnapshotOptions(anchor="2026-12-20T02:05:00Z", concurrency=1, max_runtime_seconds=12,
                                                              request_timeout_seconds=2))
    calls = [{"status": snapshot.status, "progress": snapshot.manifest.get("progress")}]
    while snapshot.status == "incomplete":
        snapshot = snapshotter_.create("resumed", SnapshotOptions(max_runtime_seconds=12), snapshot_id=snapshot.id)
        calls.append({"status": snapshot.status, "progress": snapshot.manifest.get("progress")})
        assert len(calls) < 200
    assert snapshot.status == "complete"
    assert_golden("create_resumed.txt", "### calls\n" + render_json(calls) + "\n" + render_snapshot(storage, snapshot))


@pytest.mark.unit
def test_golden_health(storage: SnapshotStorage, baseline: Any) -> None:
    findings = health_check(storage, baseline.id, "13.4.0")
    text = render_json([finding.to_full() for finding in findings], replacements(storage)) + "\n### report\n"
    text += health_report(storage.load_manifest(baseline.id), findings)
    assert_golden("health.txt", text)


@pytest.mark.unit
def test_golden_compare_pass(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    after = replay(storage, clock, baseline)
    comparison = SnapshotComparator(storage).compare(baseline.id, after.id)
    assert comparison.verdict == "PASS"
    assert_golden("compare_pass.txt", render_comparison(storage, comparison))


@pytest.mark.unit
def test_golden_compare_warn(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.value_offsets["ds-horey-influx"] = 5.0
    after = replay(storage, clock, baseline)
    comparison = SnapshotComparator(storage).compare(baseline.id, after.id)
    assert comparison.verdict == "WARN"
    assert_golden("compare_warn.txt", render_comparison(storage, comparison))


@pytest.mark.unit
def test_golden_replay_and_compare_fail(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.version = "13.4.0"
    fake.query_errors["ds-horey-pg"] = "pq: password authentication failed for user grafana-horey"
    fake.plugins = [plugin for plugin in fake.plugins if plugin["id"] != "plugin-horey-panel"]
    del fake.dashboards["dashboard-horey-sql"]
    after = replay(storage, clock, baseline)
    assert_golden("replay.txt", render_snapshot(storage, after))
    comparison = SnapshotComparator(storage).compare(baseline.id, after.id)
    assert comparison.verdict == "FAIL"
    assert_golden("compare_fail.txt", render_comparison(storage, comparison))


# MCP tools.

@pytest.fixture(name="mcp_environment")
def fixture_mcp_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    root = tmp_path / "snapshots"
    monkeypatch.setenv("HOREY_GRAFANA_SNAPSHOTS_DIR", str(root))
    fake = FakeGrafana("12.2.1").install(monkeypatch)
    time_state = freeze_time(monkeypatch)
    configurations = tmp_path / "configurations"
    configurations.mkdir()
    (configurations / "grafana_api_configuration.json").write_text(json.dumps({"server_address": URL, "token": "token-horey"}))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "grafana_api", configurations))
    return {"fake": fake, "server": mcp_server, "storage": SnapshotStorage(root), "time": time_state}


def call_tool(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> Any:
    try:
        result = asyncio.run(mcp_server.call_tool(tool_name, arguments))
    except ToolError as error_inst:
        return {"error": str(error_inst)}
    content = result.structured_content  # type: ignore[union-attr]
    return content.get("result", content) if isinstance(content, dict) and list(content) == ["result"] else content


@pytest.mark.unit
def test_golden_mcp_tools(mcp_environment: dict[str, Any]) -> None:  # pylint: disable= too-many-locals
    server, fake, storage = mcp_environment["server"], mcp_environment["fake"], mcp_environment["storage"]
    outputs: list[tuple[str, dict[str, Any], Any]] = []

    def call(tool: str, **arguments: Any) -> Any:
        output = call_tool(server, f"{SNAPSHOT_TOOL_PREFIX}{tool}", **arguments)
        outputs.append((tool, arguments, output))
        return output

    before = call("create", label="before-upgrade")
    assert before["status"] == "complete"
    health = call("health", snapshot_id=before["snapshot_id"], min_severity="info", target_version="13.4.0")
    call("get_finding", comparison_id=before["snapshot_id"], finding_id=health["findings"][0]["id"])
    fake.version = "13.4.0"
    fake.query_errors["ds-horey-pg"] = "pq: password authentication failed for user grafana-horey"
    mcp_environment["time"]["wall"] = NOW + datetime.timedelta(hours=2)
    after = call("create", label="after-upgrade", baseline_snapshot_id=before["snapshot_id"])
    comparison = call("compare", before_snapshot_id=before["snapshot_id"], after_snapshot_id=after["snapshot_id"])
    call("compare", before_snapshot_id=before["snapshot_id"], after_snapshot_id=after["snapshot_id"], classifications=["pre_existing"],
         min_severity="info", offset=1, limit=5)
    call("get_finding", comparison_id=comparison["comparison_id"], finding_id=comparison["findings"][0]["id"])
    call("get", snapshot_id=comparison["comparison_id"], path="report.md")
    call("get", snapshot_id=after["snapshot_id"], path="dashboards/dashboard-horey-status/data/2.rows.json.gz", max_characters=1000)
    call("get", snapshot_id=after["snapshot_id"], path="health/report.md", offset=10, max_characters=2000)
    call("list")
    call("list", label_contains="BEFORE", configuration_name="grafana_api_configuration.json")
    call("status", snapshot_id=after["snapshot_id"])
    call("status", snapshot_id="20261220T030700Z-before-upgrade-3fa2c1")
    call("get", snapshot_id="../etc")
    call("delete", snapshot_id=after["snapshot_id"])
    call("delete", snapshot_id=after["snapshot_id"])
    rendered = [f"### {tool} {json.dumps(arguments, sort_keys=True)}\n{render_json(output, replacements(storage))}" for tool, arguments, output in outputs]
    assert_golden("mcp_tools.txt", "\n".join(rendered) + "\n")


@pytest.mark.unit
def test_golden_mcp_incomplete_create(mcp_environment: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    server, storage = mcp_environment["server"], mcp_environment["storage"]
    ticks = itertools.count()
    monkeypatch.setattr(SnapshotClock, "monotonic", lambda self: 1000.0 + next(ticks) * 0.5)
    first = call_tool(server, f"{SNAPSHOT_TOOL_PREFIX}create", label="before-upgrade", max_runtime_seconds=10, dashboard_uids=["dashboard-horey-status"])
    assert first["status"] == "incomplete"
    status = call_tool(server, f"{SNAPSHOT_TOOL_PREFIX}status", snapshot_id=first["snapshot_id"])
    blocked = call_tool(server, f"{SNAPSHOT_TOOL_PREFIX}create", label="other")
    text = "\n".join(f"### {name}\n{render_json(output, replacements(storage))}" for name, output in
                     (("first", {key: first[key] for key in ("status", "next_call", "note")}),
                      ("status", {key: status[key] for key in ("status", "next_call", "being_written")}), ("blocked", blocked)))
    assert_golden("mcp_incomplete.txt", text + "\n")


@pytest.mark.unit
def test_golden_tool_listing(mcp_environment: dict[str, Any]) -> None:
    tools = sorted(asyncio.run(mcp_environment["server"].list_tools()), key=lambda tool: tool.name)
    listing = [{"name": tool.name, "description": tool.description, "annotations": tool.annotations.model_dump() if tool.annotations else None,
                "input_schema": tool.input_schema if hasattr(tool, "input_schema") else tool.inputSchema}
               for tool in tools if tool.name.startswith(SNAPSHOT_TOOL_PREFIX)]
    assert len(listing) == 8
    assert_golden("tool_listing.txt", render_json(listing) + "\n")


# Command line.

@pytest.mark.unit
def test_golden_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGrafana("12.2.1").install(monkeypatch)
    time_state = freeze_time(monkeypatch)
    configuration = tmp_path / "grafana_api_configuration_horey.json"
    configuration.write_text(json.dumps({"server_address": URL, "token": "token-horey"}))
    root = ["--root", str(tmp_path / "snapshots")]
    storage = SnapshotStorage(tmp_path / "snapshots")
    outputs = []

    def run(*arguments: str) -> str:
        code = main([*root, *arguments])
        captured = capsys.readouterr()
        outputs.append((list(arguments), code, captured.out, captured.err))
        return captured.out

    before = json.loads(run("create", "--configuration", str(configuration), "--label", "before-upgrade", "--context", "image_tag=tag-horey"))
    fake.query_errors["ds-horey-pg"] = "pq: password authentication failed for user grafana-horey"
    time_state["wall"] = NOW + datetime.timedelta(hours=2)
    after = json.loads(run("create", "--configuration", str(configuration), "--label", "after", "--baseline", before["snapshot_id"]))
    run("compare", before["snapshot_id"], after["snapshot_id"])
    run("compare", before["snapshot_id"], after["snapshot_id"], "--json")
    run("report", before["snapshot_id"], after["snapshot_id"])
    run("report", before["snapshot_id"])
    run("health", before["snapshot_id"], "--target-version", "13.4.0")
    run("status", after["snapshot_id"])
    run("list")
    run("export", before["snapshot_id"], str(tmp_path / "export.tar.gz"))
    run("delete", before["snapshot_id"])
    run("import", str(tmp_path / "export.tar.gz"))
    run("status", "20261220T030700Z-before-upgrade-3fa2c1")
    values = {**replacements(storage), str(tmp_path): "<tmp>"}
    text = "\n".join(f"### {' '.join(arguments)}\nexit {code}\n--- stdout\n{_render_output(out, values)}\n--- stderr\n{_render_stderr(err, values)}"
                     for arguments, code, out, err in outputs)
    assert_golden("cli.txt", text.replace(str(tmp_path), "<tmp>") + "\n")


def _render_stderr(text: str, values: dict[str, str]) -> str:
    """The progress lines "<done>/<total>" come from worker threads in any order: their count and the largest one."""
    progress = [line for line in text.splitlines() if re.fullmatch(r"\d+/\d+", line)]
    rest = [line for line in text.splitlines() if line not in progress]
    summary = f"{len(progress)} progress lines, last {max(progress, key=lambda line: int(line.split('/')[0]))}\n" if progress else ""
    return summary + _render_output("\n".join(rest), values)


def _render_output(text: str, values: dict[str, str]) -> str:
    """Printed JSON normalized, other text with the replacements."""
    try:
        return render_json(json.loads(text), values)
    except ValueError:
        return render_json(text, values)


# Public surface.

def public_surface() -> list[str]:
    """Every public top-level name defined in the snapshot modules, mcp_formatting and time_utils."""
    lines = []
    for module_name in PUBLIC_MODULES:
        module = importlib.import_module(f"horey.grafana_api.{module_name}")
        names = set()
        for node in ast.parse(Path(module.__file__).read_text(encoding="utf-8")).body:
            names |= _defined_names(node)
        lines += [f"horey.grafana_api.{module_name}: {name}" for name in sorted(names) if not name.startswith("_")]
    return lines


def _defined_names(node: ast.stmt) -> set[str]:
    """The names a top-level statement defines: a function, a class, or the names an assignment binds."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    if not isinstance(node, (ast.Assign, ast.AnnAssign)):
        return set()
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    elements = [element for target in targets for element in (target.elts if isinstance(target, ast.Tuple) else [target])]
    return {element.id for element in elements if isinstance(element, ast.Name)}


@pytest.mark.unit
def test_public_surface_is_importable() -> None:
    path = GOLDEN_DIR / "public_surface.txt"
    if os.environ.get(UPDATE_VARIABLE) and not path.exists():
        path.write_text("\n".join(public_surface()) + "\n", encoding="utf-8")
    missing = []
    for line in path.read_text(encoding="utf-8").splitlines():
        module_name, name = line.split(": ")
        if not hasattr(importlib.import_module(module_name), name):
            missing.append(line)
    assert not missing, f"no longer importable: {missing}"


# A snapshot written by an earlier horey version.

@pytest.mark.unit
def test_legacy_snapshot_loads_verifies_and_compares(tmp_path: Path, storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    if os.environ.get(LEGACY_VARIABLE):
        _write_legacy_snapshot(storage, clock, fake)
    ids = sorted(path.name for path in LEGACY_DIR.iterdir() if path.is_dir())
    assert len(ids) == 2
    root = tmp_path / "legacy"
    for snapshot_id in ids:
        shutil.copytree(LEGACY_DIR / snapshot_id, root / snapshot_id)
    legacy = SnapshotStorage(root)
    before, after = sorted(ids, key=lambda snapshot_id: legacy.load_manifest(snapshot_id)["created"])
    assert legacy.verify(before) == [] and legacy.verify(after) == []
    comparison = SnapshotComparator(legacy).compare(before, after)
    findings = [{"id": finding.id, "category": finding.category, "severity": finding.severity, "classification": finding.classification}
                for finding in comparison.findings]
    assert_golden("legacy_compare.txt", f"### verdict {comparison.verdict}\n" + render_json(findings) + "\n")


def _write_legacy_snapshot(storage: SnapshotStorage, clock: FakeClock, fake: FakeGrafana) -> None:
    """Write the legacy fixture with the current code (run once, before the snapshot code is refactored)."""
    baseline = snapshotter(storage, clock).create("before-upgrade", SnapshotOptions(dashboard_uids=["dashboard-horey-status", "dashboard-horey-sql"]))
    fake.version = "13.4.0"
    fake.query_errors["ds-horey-pg"] = "pq: password authentication failed for user grafana-horey"
    after = replay(storage, clock, baseline)
    shutil.rmtree(LEGACY_DIR, ignore_errors=True)
    for snapshot in (baseline, after):
        shutil.copytree(storage.snapshot_path(snapshot.id), LEGACY_DIR / snapshot.id, ignore=shutil.ignore_patterns(".*"))
