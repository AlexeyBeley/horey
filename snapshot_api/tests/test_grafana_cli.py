"""
Testing the Grafana snapshot through the snapshot_api command line (python -m horey.snapshot_api.cli; moved from
horey.grafana_api's snapshot CLI in the refactor's step C2) against the fake Grafana: create, resume, compare exit codes
(0 PASS, 1 WARN, 2 FAIL, 3 error), report, list, status, health, export / import, delete. Offline.
"""

import json
from pathlib import Path

import pytest

from grafana_support import URL, FakeGrafana

from horey.snapshot_api.cli import main

# pylint: disable= missing-function-docstring, unused-argument


@pytest.fixture(name="environment")
def fixture_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[FakeGrafana, Path, list[str]]:
    fake = FakeGrafana("12.2.1").install(monkeypatch)
    configurations = tmp_path / "configurations"
    configurations.mkdir()
    (configurations / "grafana_api_configuration_horey.json").write_text(json.dumps({"server_address": URL, "token": "token-horey"}))
    (configurations / "snapshot_api_configuration.json").write_text(json.dumps(
        {"product": "grafana", "name": "target_horey", "providers": {"grafana": {"configuration_name": "grafana_api_configuration_horey.json"}}}))
    return fake, configurations, ["--root", str(tmp_path / "snapshots"), "--configurations", str(configurations)]


def run(arguments: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = main(arguments)
    return code, capsys.readouterr().out


@pytest.mark.unit
def test_cli_workflow_and_exit_codes(environment: tuple[FakeGrafana, Path, list[str]], capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    fake, _, root = environment
    code, output = run([*root, "create", "--product", "grafana", "--label", "before-upgrade", "--context", "image_tag=tag-horey",
                        "--no-live-check"], capsys)
    before = json.loads(output)
    assert code == 0 and before["status"] == "complete"
    code, output = run([*root, "create", "--product", "grafana", "--label", "after", "--baseline", before["snapshot_id"], "--no-live-check"], capsys)
    after = json.loads(output)
    assert code == 0
    code, output = run([*root, "compare", before["snapshot_id"], after["snapshot_id"]], capsys)
    assert code == 0 and output.startswith("PASS: ")
    fake.datasource_health["ds-horey-influx"] = ("ERROR", "connection refused")
    code, output = run([*root, "create", "--product", "grafana", "--label", "broken", "--baseline", before["snapshot_id"], "--no-live-check"], capsys)
    broken = json.loads(output)
    assert [item["snapshot_id"] for item in broken["deleted_by_retention"]] == [], "three snapshots fit"
    code, output = run([*root, "compare", before["snapshot_id"], broken["snapshot_id"], "--json"], capsys)
    assert code == 2 and json.loads(output)["verdict"] == "FAIL"
    code, output = run([*root, "report", before["snapshot_id"], broken["snapshot_id"]], capsys)
    assert code == 0 and output.startswith("# Grafana snapshot comparison: FAIL")
    code, output = run([*root, "report", before["snapshot_id"]], capsys)
    assert code == 0 and output.startswith(f"# Grafana snapshot health: {before['snapshot_id']}")
    code, output = run([*root, "health", before["snapshot_id"], "--min-severity", "critical"], capsys)
    assert code == 0 and [item["category"] for item in json.loads(output)] == ["datasource_unhealthy"]
    code, output = run([*root, "list", "--label-contains", "before"], capsys)
    assert code == 0 and [item["label"] for item in json.loads(output)] == ["before-upgrade"]
    code, output = run([*root, "status", after["snapshot_id"]], capsys)
    assert code == 0 and json.loads(output)["status"] == "complete"
    archive = tmp_path / "before.tar.gz"
    assert run([*root, "export", before["snapshot_id"], str(archive)], capsys)[0] == 0 and archive.exists()
    assert run([*root, "delete", before["snapshot_id"]], capsys)[0] == 0
    code, output = run([*root, "import", str(archive), "--product", "grafana"], capsys)
    assert code == 0 and output.strip() == before["snapshot_id"]
    assert run([*root, "status", "20261220T030700Z-unknown-horey-000000"], capsys)[0] == 3


@pytest.mark.unit
def test_cli_warn_and_resume(environment: tuple[FakeGrafana, Path, list[str]], capsys: pytest.CaptureFixture[str]) -> None:
    fake, _, root = environment
    fake.sleep_per_query = 0.3
    code, output = run([*root, "create", "--product", "grafana", "--label", "before", "--max-runtime-seconds", "1.5", "--no-alerting"], capsys)
    incomplete = json.loads(output)
    assert code == 1 and incomplete["status"] == "incomplete"
    fake.sleep_per_query = 0
    code, output = run([*root, "resume", incomplete["snapshot_id"]], capsys)
    assert code == 0 and json.loads(output)["status"] == "complete"
    code, output = run([*root, "create", "--product", "grafana", "--label", "after", "--baseline", incomplete["snapshot_id"], "--no-alerting"], capsys)
    after = json.loads(output)
    fake.no_data.add("FROM load")
    del after
    code, output = run([*root, "create", "--product", "grafana", "--label", "after-2", "--baseline", incomplete["snapshot_id"], "--no-alerting"],
                       capsys)
    second = json.loads(output)
    code, output = run([*root, "compare", incomplete["snapshot_id"], second["snapshot_id"]], capsys)
    assert code == 1 and output.startswith("WARN: "), "a major regression: no data on one refId while the others return data"
