"""
Grafana end to end through horey.snapshot_api against the fake Grafana, compared with the golden files recorded by
horey.grafana_api 1.1.0 before the refactor (tests/golden/grafana, step A0; moved here in step G2): every file of a
snapshot and a comparison byte for byte; the summaries, the health check, the MCP tool outputs and the CLI output with
the tool renames of the refactor (grafana_api_snapshot_create -> snapshot_api_grafana_create, grafana_api_snapshot_<x> ->
snapshot_api_<x>; the next call names the snapshot_api target) and without the product keys snapshot_api adds. The legacy
snapshot written by 1.1.0 loads, verifies and compares. Offline.
"""

import asyncio
import datetime
import itertools
import json
import re
import secrets
import shutil
from pathlib import Path
from typing import Any

import pytest
from golden import GOLDEN_DIR, assert_golden, render_directory, render_json
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from horey.grafana_api.snapshot_provider import GRAFANA_DESCRIPTOR, GrafanaSnapshotProvider, SnapshotOptions
from horey.grafana_api.snapshot_report import GRAFANA_REPORT_PROFILE
from horey.grafana_api.testing.grafana_fake import NOW, URL, FakeGrafana, make_api
from horey.infrastructure_api.snapshot_engine.compare import SnapshotComparator
from horey.infrastructure_api.snapshot_engine.health import health_check
from horey.infrastructure_api.snapshot_engine.report import health_report
from horey.infrastructure_api.snapshot_engine.runtime import SnapshotClock, Snapshotter
from horey.mcp.mcp_tools_registry import MCPToolsRegistry
from horey.snapshot_api.cli import main
from horey.snapshot_api.grafana_product import GrafanaProduct
from horey.snapshot_api.mcp_tools import register_mcp_tools
from horey.snapshot_contract import timeutil
from horey.snapshot_contract.testing import FakeClock

# pylint: disable= missing-function-docstring, redefined-outer-name

LEGACY_DIR = GOLDEN_DIR / "grafana" / "legacy_snapshot"
CONFIGURATION = "grafana_api_configuration.json"
TARGET = {"product": "grafana", "name": "target_horey", "providers": {"grafana": {"configuration_name": CONFIGURATION}}}
ADDED_KEYS = ("product", "products")


@pytest.fixture(autouse=True)
def deterministic_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    counter = itertools.count(1)
    monkeypatch.setattr(secrets, "token_hex", lambda nbytes=None: f"{next(counter):06x}")


@pytest.fixture(name="clock")
def fixture_clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(name="fake")
def fixture_fake(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> FakeGrafana:
    monkeypatch.setattr(timeutil, "utc_now", lambda: NOW)
    return FakeGrafana("12.2.1", clock).install(monkeypatch)


@pytest.fixture(name="storage")
def fixture_storage(tmp_path: Path) -> Any:
    return GrafanaProduct().storage(tmp_path / "snapshots")


def snapshotter(storage: Any, clock: FakeClock) -> Snapshotter:
    return Snapshotter(GrafanaSnapshotProvider(make_api(), CONFIGURATION), storage, configuration_name=CONFIGURATION, clock=clock)


def freeze_time(monkeypatch: pytest.MonkeyPatch, wall: datetime.datetime = NOW) -> dict[str, Any]:
    state: dict[str, Any] = {"wall": wall}
    monkeypatch.setattr(SnapshotClock, "now", lambda self: state["wall"])
    monkeypatch.setattr(SnapshotClock, "monotonic", lambda self: 1000.0)
    monkeypatch.setattr(SnapshotClock, "sleep", lambda self, seconds: None)
    monkeypatch.setattr(timeutil, "utc_now", lambda: state["wall"])
    return state


def replacements(storage: Any) -> dict[str, str]:
    ret = {str(storage.root): "<root>"}
    if storage.created_at():
        ret[str(storage.created_at())] = "<storage_created>"
    return ret


def without_added_keys(value: Any) -> Any:
    """The output without the product keys snapshot_api adds."""
    if isinstance(value, dict):
        return {key: without_added_keys(item) for key, item in value.items() if key not in ADDED_KEYS}
    if isinstance(value, list):
        return [without_added_keys(item) for item in value]
    return value


def render_snapshot(storage: Any, snapshot: Any) -> str:
    values = replacements(storage)
    return "### summary\n" + render_json(snapshot.summary(), values) + "\n### files\n" + render_directory(storage.snapshot_path(snapshot.id), values)


def render_comparison(storage: Any, comparison: Any) -> str:
    return f"### verdict {comparison.verdict}, partial {comparison.partial}\n### files\n" + render_directory(storage.comparison_path(comparison.id),
                                                                                                          replacements(storage))


def replay(storage: Any, clock: FakeClock, baseline: Any) -> Any:
    clock.wall = NOW + datetime.timedelta(hours=2)
    return snapshotter(storage, clock).create("after-upgrade", SnapshotOptions(), baseline_id=baseline.id)


@pytest.fixture(name="baseline")
def fixture_baseline(storage: Any, clock: FakeClock, fake: FakeGrafana) -> Any:
    del fake
    return snapshotter(storage, clock).create("before-upgrade", SnapshotOptions())


@pytest.mark.unit
def test_complete_create(storage: Any, baseline: Any) -> None:
    assert_golden("grafana/create_complete.txt", render_snapshot(storage, baseline))


@pytest.mark.unit
def test_resumed_create(storage: Any, clock: FakeClock, fake: FakeGrafana) -> None:
    fake.seconds_per_request = 1.0
    snapshotter_ = snapshotter(storage, clock)
    snapshot = snapshotter_.create("resumed", SnapshotOptions(anchor="2026-12-20T02:05:00Z", concurrency=1, max_runtime_seconds=12, request_timeout_seconds=2))
    calls = [{"status": snapshot.status, "progress": snapshot.manifest.get("progress")}]
    while snapshot.status == "incomplete":
        snapshot = snapshotter_.create("resumed", SnapshotOptions(max_runtime_seconds=12), snapshot_id=snapshot.id)
        calls.append({"status": snapshot.status, "progress": snapshot.manifest.get("progress")})
    assert_golden("grafana/create_resumed.txt", "### calls\n" + render_json(calls) + "\n" + render_snapshot(storage, snapshot))


@pytest.mark.unit
def test_health(storage: Any, baseline: Any) -> None:
    findings = health_check(storage, GRAFANA_DESCRIPTOR, baseline.id, None, "13.4.0")
    text = render_json([finding.to_full() for finding in findings], replacements(storage)) + "\n### report\n"
    assert_golden("grafana/health.txt", text + health_report(storage.load_manifest(baseline.id), findings, GRAFANA_REPORT_PROFILE))


@pytest.mark.unit
def test_compare_pass(storage: Any, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    del fake
    comparison = SnapshotComparator(storage, GRAFANA_DESCRIPTOR).compare(baseline.id, replay(storage, clock, baseline).id)
    assert_golden("grafana/compare_pass.txt", render_comparison(storage, comparison))


@pytest.mark.unit
def test_compare_warn(storage: Any, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.value_offsets["ds-horey-influx"] = 5.0
    comparison = SnapshotComparator(storage, GRAFANA_DESCRIPTOR).compare(baseline.id, replay(storage, clock, baseline).id)
    assert_golden("grafana/compare_warn.txt", render_comparison(storage, comparison))


@pytest.mark.unit
def test_replay_and_compare_fail(storage: Any, clock: FakeClock, fake: FakeGrafana, baseline: Any) -> None:
    fake.version = "13.4.0"
    fake.query_errors["ds-horey-pg"] = "pq: password authentication failed for user grafana-horey"
    fake.plugins = [plugin for plugin in fake.plugins if plugin["id"] != "plugin-horey-panel"]
    del fake.dashboards["dashboard-horey-sql"]
    after = replay(storage, clock, baseline)
    assert_golden("grafana/replay.txt", render_snapshot(storage, after))
    assert_golden("grafana/compare_fail.txt", render_comparison(storage, SnapshotComparator(storage, GRAFANA_DESCRIPTOR).compare(baseline.id, after.id)))


# MCP tools.

@pytest.fixture(name="mcp_environment")
def fixture_mcp_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    root = tmp_path / "snapshots"
    monkeypatch.setenv("HOREY_GRAFANA_SNAPSHOTS_DIR", str(root))
    fake = FakeGrafana("12.2.1").install(monkeypatch)
    time_state = freeze_time(monkeypatch)
    configurations = tmp_path / "configurations"
    configurations.mkdir()
    (configurations / CONFIGURATION).write_text(json.dumps({"server_address": URL, "token": "token-horey"}))
    (configurations / "snapshot_api_configuration.json").write_text(json.dumps(TARGET))
    mcp_server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(mcp_server, "snapshot_api", configurations))
    return {"fake": fake, "server": mcp_server, "storage": GrafanaProduct().storage(root), "time": time_state}


def call_tool(mcp_server: MCPServer, tool_name: str, **arguments: Any) -> Any:
    try:
        result = asyncio.run(mcp_server.call_tool(tool_name, arguments))
    except ToolError as error_inst:
        return {"error": str(error_inst)}
    content = result.structured_content  # type: ignore[union-attr]
    return content.get("result", content) if isinstance(content, dict) and list(content) == ["result"] else content


@pytest.mark.unit
def test_mcp_tools(mcp_environment: dict[str, Any]) -> None:
    server, fake, storage = mcp_environment["server"], mcp_environment["fake"], mcp_environment["storage"]
    outputs: list[tuple[str, dict[str, Any], Any]] = []

    def call(step: str, tool: str, legacy_arguments: dict[str, Any] | None = None, **arguments: Any) -> Any:
        output = call_tool(server, f"snapshot_api_{tool}", **arguments)
        outputs.append((step, arguments if legacy_arguments is None else legacy_arguments, without_added_keys(output)))
        return output

    before = call("create", "grafana_create", label="before-upgrade")
    health = call("health", "health", snapshot_id=before["snapshot_id"], min_severity="info", target_version="13.4.0")
    call("get_finding", "get_finding", comparison_id=before["snapshot_id"], finding_id=health["findings"][0]["id"])
    fake.version = "13.4.0"
    fake.query_errors["ds-horey-pg"] = "pq: password authentication failed for user grafana-horey"
    mcp_environment["time"]["wall"] = NOW + datetime.timedelta(hours=2)
    after = call("create", "grafana_create", label="after-upgrade", baseline_snapshot_id=before["snapshot_id"])
    comparison = call("compare", "compare", before_snapshot_id=before["snapshot_id"], after_snapshot_id=after["snapshot_id"])
    call("compare", "compare", before_snapshot_id=before["snapshot_id"], after_snapshot_id=after["snapshot_id"], classifications=["pre_existing"],
         min_severity="info", offset=1, limit=5)
    call("get_finding", "get_finding", comparison_id=comparison["comparison_id"], finding_id=comparison["findings"][0]["id"])
    call("get", "get", snapshot_id=comparison["comparison_id"], path="report.md")
    call("get", "get", snapshot_id=after["snapshot_id"], path="dashboards/dashboard-horey-status/data/2.rows.json.gz", max_characters=1000)
    call("get", "get", snapshot_id=after["snapshot_id"], path="health/report.md", offset=10, max_characters=2000)
    call("list", "list")
    call("list", "list", {"label_contains": "BEFORE", "configuration_name": CONFIGURATION}, label_contains="BEFORE",
         configuration_name="snapshot_api_configuration.json")
    call("status", "status", snapshot_id=after["snapshot_id"])
    call("status", "status", snapshot_id="20261220T030700Z-before-upgrade-3fa2c1")
    call("get", "get", snapshot_id="../etc")
    call("delete", "delete", snapshot_id=after["snapshot_id"])
    call("delete", "delete", snapshot_id=after["snapshot_id"])
    rendered = [f"### {step} {json.dumps(arguments, sort_keys=True)}\n{render_json(output, replacements(storage))}" for step, arguments, output in outputs]
    assert_golden("grafana/mcp_tools.txt", "\n".join(rendered) + "\n")


@pytest.mark.unit
def test_mcp_incomplete_create(mcp_environment: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    server, storage = mcp_environment["server"], mcp_environment["storage"]
    ticks = itertools.count()
    monkeypatch.setattr(SnapshotClock, "monotonic", lambda self: 1000.0 + next(ticks) * 0.5)
    first = call_tool(server, "snapshot_api_grafana_create", label="before-upgrade", max_runtime_seconds=10, dashboard_uids=["dashboard-horey-status"])
    assert first["status"] == "incomplete"
    status = call_tool(server, "snapshot_api_status", snapshot_id=first["snapshot_id"])
    blocked = call_tool(server, "snapshot_api_grafana_create", label="other")
    text = "\n".join(f"### {name}\n{render_json(output, replacements(storage))}" for name, output in
                     (("first", {key: first[key] for key in ("status", "next_call", "note")}),
                      ("status", {key: status[key] for key in ("status", "next_call", "being_written")}), ("blocked", blocked)))
    assert_golden("grafana/mcp_incomplete.txt", text + "\n")


@pytest.mark.unit
def test_tool_listing(mcp_environment: dict[str, Any]) -> None:
    tools = sorted(asyncio.run(mcp_environment["server"].list_tools()), key=lambda tool: tool.name)
    listing = [{"name": tool.name, "description": tool.description, "annotations": tool.annotations.model_dump() if tool.annotations else None,
                "input_schema": tool.input_schema if hasattr(tool, "input_schema") else tool.inputSchema} for tool in tools]
    assert {tool["name"] for tool in listing} >= {"snapshot_api_grafana_create", "snapshot_api_compare", "snapshot_api_list_configurations"}
    assert_golden("tool_listing.txt", render_json(listing) + "\n")


# Command line.

@pytest.mark.unit
def test_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:  # pylint: disable= too-many-locals
    fake = FakeGrafana("12.2.1").install(monkeypatch)
    time_state = freeze_time(monkeypatch)
    configurations = tmp_path / "configurations"
    configurations.mkdir()
    (configurations / "grafana_api_configuration_horey.json").write_text(json.dumps({"server_address": URL, "token": "token-horey"}))
    (configurations / "snapshot_api_configuration.json").write_text(json.dumps({**TARGET, "providers": {"grafana": {
        "configuration_name": "grafana_api_configuration_horey.json"}}}))
    legacy_configuration = str(tmp_path / "grafana_api_configuration_horey.json")
    root = ["--root", str(tmp_path / "snapshots"), "--configurations", str(configurations)]
    storage = GrafanaProduct().storage(tmp_path / "snapshots")
    outputs = []

    def run(legacy: list[str], *arguments: str) -> str:
        code = main([*root, *arguments])
        captured = capsys.readouterr()
        outputs.append((legacy, code, captured.out, captured.err))
        return captured.out

    before = json.loads(run(["create", "--configuration", legacy_configuration, "--label", "before-upgrade", "--context", "image_tag=tag-horey"],
                            "create", "--product", "grafana", "--label", "before-upgrade", "--context", "image_tag=tag-horey"))
    fake.query_errors["ds-horey-pg"] = "pq: password authentication failed for user grafana-horey"
    time_state["wall"] = NOW + datetime.timedelta(hours=2)
    after = json.loads(run(["create", "--configuration", legacy_configuration, "--label", "after", "--baseline", before["snapshot_id"]],
                           "create", "--product", "grafana", "--label", "after", "--baseline", before["snapshot_id"]))
    ids = [before["snapshot_id"], after["snapshot_id"]]
    for arguments in (["compare", *ids], ["compare", *ids, "--json"], ["report", *ids], ["report", ids[0]], ["health", ids[0], "--target-version", "13.4.0"],
                      ["status", ids[1]], ["list"], ["export", ids[0], str(tmp_path / "export.tar.gz")], ["delete", ids[0]]):
        run(arguments, *arguments)
    run(["import", str(tmp_path / "export.tar.gz")], "import", str(tmp_path / "export.tar.gz"), "--product", "grafana")
    run(["status", "20261220T030700Z-before-upgrade-3fa2c1"], "status", "20261220T030700Z-before-upgrade-3fa2c1")
    values = {**replacements(storage), str(tmp_path): "<tmp>"}
    text = "\n".join(f"### {' '.join(legacy)}\nexit {code}\n--- stdout\n{_render_output(out, values)}\n--- stderr\n{_render_stderr(err, values)}"
                     for legacy, code, out, err in outputs)
    assert_golden("grafana/cli.txt", text.replace(str(tmp_path), "<tmp>") + "\n")


def _render_stderr(text: str, values: dict[str, str]) -> str:
    progress = [line for line in text.splitlines() if re.fullmatch(r"\d+/\d+", line)]
    rest = [line for line in text.splitlines() if line not in progress]
    summary = f"{len(progress)} progress lines, last {max(progress, key=lambda line: int(line.split('/')[0]))}\n" if progress else ""
    return summary + _render_output("\n".join(rest), values)


def _render_output(text: str, values: dict[str, str]) -> str:
    try:
        return render_json(without_added_keys(json.loads(text)), values)
    except ValueError:
        return render_json(text, values)


# A snapshot written by horey.grafana_api 1.1.0.

@pytest.mark.unit
def test_legacy_snapshot_loads_verifies_and_compares(tmp_path: Path) -> None:
    ids = sorted(path.name for path in LEGACY_DIR.iterdir() if path.is_dir())
    for snapshot_id in ids:
        shutil.copytree(LEGACY_DIR / snapshot_id, tmp_path / "legacy" / snapshot_id)
    storage = GrafanaProduct().storage(tmp_path / "legacy")
    before, after = sorted(ids, key=lambda snapshot_id: storage.load_manifest(snapshot_id)["created"])
    assert storage.verify(before) == [] and storage.verify(after) == []
    comparison = SnapshotComparator(storage, GRAFANA_DESCRIPTOR).compare(before, after)
    findings = [{"id": finding.id, "category": finding.category, "severity": finding.severity, "classification": finding.classification}
                for finding in comparison.findings]
    assert_golden("grafana/legacy_compare.txt", f"### verdict {comparison.verdict}\n" + render_json(findings) + "\n")
