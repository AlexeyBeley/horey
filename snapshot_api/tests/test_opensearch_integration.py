"""
OpenSearch end to end through snapshot_api's MCP tools and CLI, on the engine: the REST provider on the fake cluster,
the AWS provider with its AWS reads faked (its records, manifest, compare and health are the real ones), time frozen at
the fake's now. The tools' listing, the preflight (passed, a failure matrix, a failed gate), before / after snapshots
with an upgrade (PASS: expected changes only), A/A determinism, a regression (FAIL), the request ceiling, a refused
create, the CLI. Offline.
"""

import asyncio
import datetime
import json
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from horey.infrastructure_api.opensearch_aws_snapshot import provider as aws_provider_module
from horey.infrastructure_api.opensearch_aws_snapshot.provider import OpenSearchAWSSnapshotProvider
from horey.infrastructure_api.snapshot_engine.runtime import SnapshotClock
from horey.mcp.mcp_tools_registry import MCPToolsRegistry
from horey.opensearch_api.testing.opensearch_fake import FINGERPRINT_FIELD, JOB_ID_FIELD, NOW, TIMESTAMP_FIELD, URL, FakeOpenSearch
from horey.snapshot_api.cli import main
from horey.snapshot_api.mcp_tools import register_mcp_tools
from horey.snapshot_api.opensearch_product import OpenSearchProduct
from horey.snapshot_contract import timeutil
from horey.snapshot_contract.model import Phase, PreflightCheck, PreflightResult

# pylint: disable= missing-function-docstring

ANCHOR = "2026-12-20T02:05:00Z"
TARGET = {"product": "opensearch", "name": "target_horey",
          "providers": {"rest": {"configuration_name": "opensearch_api_configuration_horey.json"},
                        "aws": {"configuration_name": "infrastructure_api_configuration_horey.json", "domain_name": "domain-horey", "region": "eu-west-1"}},
          "profile": {"index_patterns": ["index_horey-*"], "timestamp_field": TIMESTAMP_FIELD, "fingerprint_fields": [FINGERPRINT_FIELD],
                      "job_id_field": JOB_ID_FIELD, "known_oddities": ["index_horey-odd*"]},
          "load": {"concurrency": 2, "data_window_days": 2}}
AWS_STATE: dict[str, Any] = {}


class FakeAWSProvider(OpenSearchAWSSnapshotProvider):
    """
    The AWS provider with its AWS reads faked by AWS_STATE (engine version, upgrades).
    """

    def configure_client(self, timeout: float, deadline: float | None, clock: Any, budget: float | None = None) -> Any:
        del timeout, deadline, clock, budget
        return "aws-client"

    def preflight_checks(self, options: Any) -> list[PreflightCheck]:
        del options
        domain = {"domain_name": self.domain_name, "region": self.region, "endpoint": "search.horey.com", "engine_version": AWS_STATE["engine_version"],
                  "account_id": "123456789012", "processing": False, "upgrade_processing": False}
        return [PreflightCheck("aws.identity", "aws", "gate", "AWS credentials", lambda ctx: PreflightResult.passed({"identity": "user:horey"}), stage="gate"),
                PreflightCheck("aws.domain", "aws", "gate", "The domain", lambda ctx: PreflightResult.passed(domain), stage="gate"),
                PreflightCheck("aws.domain_config", "aws", "aws", "DescribeDomainConfig", lambda ctx: PreflightResult.passed())]

    def capture_phases(self, ctx: Any) -> list[Phase]:
        def domain(_ctx: Any) -> bool:
            ctx.write("domain/status.json", {"EngineVersion": AWS_STATE["engine_version"], "ServiceSoftwareOptions": {"CurrentVersion": "R-horey"}})
            ctx.write("domain/upgrade_history.json", {"UpgradeHistories": list(AWS_STATE["upgrades"])})
            return True

        return [Phase("domain", domain)]

    def capture_progress(self, ctx: Any) -> None:
        ctx.manifest.setdefault("progress", {}).setdefault("domain", {"done": 0, "total": 2, "errors": 0})


@pytest.fixture(name="env")
def fixture_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    root = tmp_path / "snapshots"
    monkeypatch.setenv("HOREY_OPENSEARCH_SNAPSHOTS_DIR", str(root))
    fake = FakeOpenSearch("3.7.0").install(monkeypatch)
    wall = {"now": NOW}
    monkeypatch.setattr(SnapshotClock, "now", lambda self: wall["now"])
    monkeypatch.setattr(SnapshotClock, "monotonic", lambda self: 1000.0)
    monkeypatch.setattr(SnapshotClock, "sleep", lambda self, seconds: None)
    monkeypatch.setattr(timeutil, "utc_now", lambda: wall["now"])
    monkeypatch.setattr(aws_provider_module, "OpenSearchAWSSnapshotProvider", FakeAWSProvider)
    monkeypatch.setattr(OpenSearchProduct, "environment_api", staticmethod(lambda path: None))
    AWS_STATE.clear()
    AWS_STATE.update({"engine_version": "OpenSearch_3.7", "upgrades": []})
    configurations = tmp_path / "configurations"
    configurations.mkdir()
    (configurations / "opensearch_api_configuration_horey.json").write_text(json.dumps({"server_address": URL, "user": "user-horey",
                                                                                        "password": "password-horey"}))
    (configurations / "infrastructure_api_configuration_horey.json").write_text(json.dumps({"region": "eu-west-1"}))
    (configurations / "snapshot_api_configuration_opensearch.json").write_text(json.dumps(TARGET))
    server = MCPServer("horey")
    register_mcp_tools(MCPToolsRegistry(server, "snapshot_api", configurations))
    return {"fake": fake, "server": server, "wall": wall, "root": root, "configurations": configurations}


def call(server: MCPServer, tool: str, **arguments: Any) -> Any:
    result = asyncio.run(server.call_tool(f"snapshot_api_{tool}", arguments))
    content = result.structured_content  # type: ignore[union-attr]
    return content.get("result", content) if isinstance(content, dict) and list(content) == ["result"] else content


def create(server: MCPServer, label: str, **arguments: Any) -> dict[str, Any]:
    result = call(server, "opensearch_create", label=label, anchor=ANCHOR, **arguments)
    calls = 1
    while result.get("next_call"):
        result = call(server, "opensearch_create", **result["next_call"]["arguments"])
        calls += 1
        assert calls < 20, result
    assert result["status"] == "complete", result
    return result


def later(env: dict[str, Any], hours: int) -> None:
    """
    The engine's clock and the server's (its Date header) move together: the preflight checks the skew.
    """

    env["wall"]["now"] = env["fake"].now = NOW + datetime.timedelta(hours=hours)


def upgrade(env: dict[str, Any]) -> None:
    env["fake"].upgrade("3.9.0")
    AWS_STATE["engine_version"] = "OpenSearch_3.9"
    AWS_STATE["upgrades"] = [{"UpgradeStatus": "SUCCEEDED", "StartTimestamp": "2026-12-20T04:00:00Z"}]


@pytest.mark.unit
def test_tools_are_listed(env: dict[str, Any]) -> None:
    tools = {tool.name: tool for tool in asyncio.run(env["server"].list_tools())}
    preflight, creating = tools["snapshot_api_opensearch_preflight"], tools["snapshot_api_opensearch_create"]
    assert preflight.annotations.read_only_hint is True and creating.annotations.destructive_hint is True
    assert "at most 2 requests in flight per endpoint" in creating.description and "ALL failures are listed" in preflight.description


@pytest.mark.unit
def test_preflight(env: dict[str, Any]) -> None:
    passed = call(env["server"], "opensearch_preflight", target_version="3.9")
    assert passed["status"] == "passed" and passed["failures"] == [] and passed["target"] == "snapshot_api_configuration_opensearch.json"
    assert {item["id"] for item in passed["not_available"]} == {"opensearch.alerting.workflows", "opensearch.ism.snapshot_management"}
    assert passed["next_steps"] == ["snapshot_api_opensearch_create(label='before-upgrade')"]
    env["fake"].permanent_failures["_plugins/_security/api/roles"] = (403, {"error": "no permissions"})
    env["fake"].permanent_failures["_cat/allocation"] = (403, {"error": "no permissions"})
    failed = call(env["server"], "opensearch_preflight")
    assert failed["status"] == "preflight_failed" and not failed["gate_failed"]
    assert {item["id"] for item in failed["failures"]} == {"opensearch.security.roles", "opensearch.security.rolesmapping", "opensearch.cluster.allocation"}
    assert all(item.get("fix") and item.get("permission") for item in failed["failures"])
    env["fake"].permanent_failures[""] = (401, {"error": "unauthorized"})
    gate = call(env["server"], "opensearch_preflight")
    assert gate["gate_failed"] and [item["id"] for item in gate["failures"]] == ["opensearch.access"], "a failed gate is reported alone"


@pytest.mark.unit
def test_upgrade_compares_clean(env: dict[str, Any]) -> None:
    server = env["server"]
    before = create(server, "before-upgrade", target_version="3.9")
    assert before["next_steps"][0] == f"snapshot_api_health(snapshot_id={before['snapshot_id']!r})"
    health = call(server, "health", snapshot_id=before["snapshot_id"], target_version="3.9", min_severity="info")
    assert "index_not_green" in json.dumps(health)
    upgrade(env)
    later(env, 2)
    after = create(server, "after-upgrade", baseline_snapshot_id=before["snapshot_id"])
    comparison = call(server, "compare", before_snapshot_id=before["snapshot_id"], after_snapshot_id=after["snapshot_id"], min_severity="info",
                      classifications=["regression", "unknown", "environment_change", "expected_upgrade_change"])
    assert comparison["verdict"] == "PASS", comparison
    categories = {finding["category"]: finding["classification"] for finding in comparison["findings"]}
    assert categories["domain_engine_version_changed"] == "expected_upgrade_change"
    assert categories["plugin_version_changed"] == "expected_upgrade_change"


@pytest.mark.unit
def test_a_a_determinism(env: dict[str, Any]) -> None:
    server = env["server"]
    before = create(server, "before")
    later(env, 1)
    after = create(server, "after", baseline_snapshot_id=before["snapshot_id"])
    comparison = call(server, "compare", before_snapshot_id=before["snapshot_id"], after_snapshot_id=after["snapshot_id"], min_severity="info")
    assert comparison["verdict"] == "PASS" and comparison["findings"] == [], comparison
    before_dir, after_dir = env["root"] / before["snapshot_id"], env["root"] / after["snapshot_id"]
    data = sorted(path.relative_to(before_dir) for path in before_dir.rglob("*.json") if path.parts[len(before_dir.parts)] in ("data", "indices", "alerting")
                  and path.name != "plan.json")  # the plan records where the replay's index list came from
    assert data and all((before_dir / path).read_bytes() == (after_dir / path).read_bytes() for path in data), "byte-equal captures"


@pytest.mark.unit
def test_regression_fails(env: dict[str, Any]) -> None:
    server, fake = env["server"], env["fake"]
    before = create(server, "before")
    fake.monitors["monitor-horey-1"]["enabled"] = False
    fake.channels.clear()
    after = create(server, "after", baseline_snapshot_id=before["snapshot_id"])
    comparison = call(server, "compare", before_snapshot_id=before["snapshot_id"], after_snapshot_id=after["snapshot_id"])
    assert comparison["verdict"] == "FAIL"
    assert {"monitor_disabled", "notification_channel_missing"} <= {finding["category"] for finding in comparison["findings"]}


@pytest.mark.unit
def test_request_ceiling(env: dict[str, Any]) -> None:
    env["fake"].request_seconds = 0.002
    create(env["server"], "before")
    assert env["fake"].max_in_flight <= 2


@pytest.mark.unit
def test_create_refused_when_the_preflight_fails(env: dict[str, Any]) -> None:
    env["fake"].permanent_failures["_plugins/_security/api/internalusers"] = (403, {"error": "no permissions"})
    with pytest.raises(ToolError, match=r"PreflightError: GET _plugins/_security/api/internalusers: HTTP 403"):
        asyncio.run(env["server"].call_tool("snapshot_api_opensearch_create", {"label": "before", "anchor": ANCHOR}))
    assert not env["root"].exists() or not [path for path in env["root"].iterdir() if path.is_dir()], "nothing created"


@pytest.mark.unit
def test_create_arguments_are_checked(env: dict[str, Any]) -> None:
    for arguments, message in (({"max_runtime_seconds": 5}, "max_runtime_seconds must be between 10 and 600"),
                               ({"concurrency": 3}, "concurrency must be 1 or 2")):
        with pytest.raises(ToolError, match=message):
            asyncio.run(env["server"].call_tool("snapshot_api_opensearch_create", {"label": "before", **arguments}))


@pytest.mark.unit
def test_cli(env: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    root = ["--root", str(env["root"]), "--configurations", str(env["configurations"])]
    assert main([*root, "preflight", "--product", "opensearch", "--target-version", "3.9", "--data-window-days", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "passed"
    assert main([*root, "create", "--product", "opensearch", "--label", "before", "--anchor", ANCHOR, "--no-data", "--kind", "engine_upgrade"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["status"] == "complete"
    manifest = json.loads((env["root"] / summary["snapshot_id"] / "manifest.json").read_text())
    assert manifest["options"]["include_data"] is False and manifest["options"]["profile"] == TARGET["profile"] and manifest["product"] == "opensearch"
